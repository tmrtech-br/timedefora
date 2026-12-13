"""BUG-0109: limites por caracteres Unicode, sem truncamento ou eco de segredos."""
import pytest

from conftest import Api, last_email, login, make_user


def registration(password):
    return dict(full_name='Pessoa Teste', username='boundary', email='boundary@example.test',
                password=password, password_confirm=password, accept_terms=True, accept_privacy=True)


@pytest.mark.parametrize('size', [64, 127, 128])
@pytest.mark.parametrize('character', ['x', '😀'])
def test_register_login_change_reset_long_password(size, character):
    api = Api()
    password = 'Ab1!' + character * (size - 4)
    assert api.post('/auth/register', json=registration(password)).status_code == 201
    user = {'email': 'boundary@example.test', 'password': password}
    api = login(user)
    changed = 'Cd2!' + character * (size - 4)
    assert api.post('/me/password', json=dict(current_password=password, new_password=changed,
                    new_password_confirm=changed)).status_code == 200
    api = login({**user, 'password': changed})
    assert api.post('/auth/password/forgot', json={'email': user['email']}).status_code == 200
    import re
    token = re.search(r'token=([\w-]+)', last_email(user['email'])['body_text']).group(1)
    reset = 'Ef3!' + character * (size - 4)
    assert api.post('/auth/password/reset', json=dict(token=token, password=reset,
                    password_confirm=reset)).status_code == 200
    login({**user, 'password': reset})
    assert api.post('/auth/login', json={**user, 'password': reset[:-1] + 'z'}).status_code == 401


@pytest.mark.parametrize('character,size', [('x', 129), ('😀', 129), ('x', 16384)])
@pytest.mark.parametrize('route,field', [('/auth/register', 'password'), ('/auth/register', 'password_confirm'),
    ('/auth/login', 'password'), ('/auth/password/reset', 'password'),
    ('/auth/password/reset', 'password_confirm'), ('/me/password', 'current_password'),
    ('/me/password', 'new_password'), ('/me/password', 'new_password_confirm')])
def test_api_rejects_before_hash_without_echo(monkeypatch, route, field, character, size):
    from app.core import security
    user = make_user()
    api = login(user)
    def forbidden_hash(*args):
        pytest.fail('Uma entrada excessiva chegou ao hash')
    monkeypatch.setattr(security, 'hash_password', forbidden_hash)
    monkeypatch.setattr(security, 'verify_password', forbidden_hash)
    oversized = 'Ab1!' + character * (size - 4)
    payload = {**registration('Abcdef123!'), 'token': 'invalid', 'current_password': user['password'],
               'new_password': 'Changed123!', 'new_password_confirm': 'Changed123!', field: oversized}
    response = api.post(route, json=payload)
    assert response.status_code == 422
    assert response.json()['fields'][field] == 'A senha deve ter no máximo 128 caracteres.'
    assert oversized not in response.text


LONE_SURROGATE = 'Ab1!\ud800' + 'x' * 8


def test_lone_surrogate_helpers_never_raise():
    from app.core import security
    assert security.password_encodable('Ab1!😀xxxxxxxx')
    assert not security.password_encodable(LONE_SURROGATE)
    assert security.password_problems(LONE_SURROGATE) == [security.PASSWORD_INVALID_CHARS_MESSAGE]
    assert security.verify_password(None, LONE_SURROGATE) is False
    assert security.verify_password(security.hash_password('Valida123!'), LONE_SURROGATE) is False
    with pytest.raises(ValueError):
        security.hash_password(LONE_SURROGATE)


def test_lone_surrogate_is_controlled_error_not_500():
    message = 'A senha contém caracteres inválidos.'
    api = Api()
    response = api.post('/auth/register', json=registration(LONE_SURROGATE))
    assert response.status_code == 422
    assert response.json()['fields']['password'] == message
    assert LONE_SURROGATE not in response.text
    user = make_user()
    response = Api().post('/auth/login', json={'email': user['email'], 'password': LONE_SURROGATE})
    assert response.status_code == 401
    api = login(user)
    response = api.post('/me/password', json=dict(current_password=user['password'], new_password=LONE_SURROGATE,
                        new_password_confirm=LONE_SURROGATE))
    assert response.status_code == 422
    assert response.json()['fields']['new_password'] == message
    response = api.post('/me/password', json=dict(current_password=LONE_SURROGATE, new_password='Changed123!',
                        new_password_confirm='Changed123!'))
    assert response.status_code in (400, 401, 403, 422)
    login(user)  # a senha original continua valendo
