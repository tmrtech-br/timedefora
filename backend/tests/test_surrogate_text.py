"""Card 311: texto Unicode inválido deve falhar sem eco nem efeitos colaterais."""
import json
from uuid import uuid4

import pytest

from conftest import Api, admin_api, login, make_user
from app.core import db
from app.core.errors import AppError
from app.services import auth
from app.core.text_validation import INVALID_TEXT_MESSAGE, validate_text

BAD = 'Privado\ud800Texto'


def raw(api, method, path, payload):
    return api.c.request(method, path, content=json.dumps(payload).encode('ascii'),
                         headers=api._h({'content-type': 'application/json'}))


def rejected(response):
    assert response.status_code == 422
    assert response.json()['code'] == 'validation_error'
    assert 'Privado' not in response.text
    assert '\\ud800' not in response.text.lower()


@pytest.mark.parametrize('field', ['full_name', 'username', 'email'])
def test_public_registration(field):
    payload = dict(full_name='Pessoa Teste', username='unicodeuser', email='unicode@example.test',
                   password='SenhaForte123!', password_confirm='SenhaForte123!',
                   accept_terms=True, accept_privacy=True)
    payload[field] = BAD
    rejected(raw(Api(), 'POST', '/auth/register', payload))


@pytest.mark.parametrize('path', ['/auth/login', '/auth/password/forgot'])
def test_public_email(path):
    rejected(raw(Api(), 'POST', path, {'email': BAD, 'password': 'SenhaForte123!'}))


@pytest.mark.parametrize('case', ['register_name', 'register_email', 'login', 'forgot'])
def test_direct_auth_before_side_effects(case, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Entrada inválida alcançou rate limit/hash/banco')
    monkeypatch.setattr(auth.security, 'rate_limit', forbidden)
    monkeypatch.setattr(auth.security, 'hash_password', forbidden)
    data = dict(full_name='Pessoa Teste', username='unicodeuser', email='unicode@example.test',
                password='SenhaForte123!', password_confirm='SenhaForte123!',
                accept_terms=True, accept_privacy=True)
    if case.startswith('register'):
        data['full_name' if case == 'register_name' else 'email'] = BAD
        call = lambda: auth.register(data, '127.0.0.1', 'pytest')
    elif case == 'login':
        call = lambda: auth.login(BAD, 'SenhaForte123!', '127.0.0.1', 'pytest')
    else:
        call = lambda: auth.forgot_password(BAD, '127.0.0.1')
    with pytest.raises(AppError) as exc:
        call()
    assert (exc.value.status, exc.value.code) == (422, 'validation_error')
    assert 'Privado' not in exc.value.message


@pytest.mark.parametrize('exists', [True, False])
def test_patch_dict_all_text_fields(exists):
    api, _ = admin_api()
    with db.tx() as conn:
        game = db.insert(conn, 'games', {'slug': 'unicode', 'title': 'Original'})
    gid = str(game['id'] if exists else uuid4())
    for field in ('title', 'description', 'short_description', 'cover_url', 'banner_url',
                  'trailer_url', 'requirements', 'image_rights_notes'):
        rejected(raw(api, 'PATCH', f'/admin/games/{gid}', {field: BAD}))
    with db.tx() as conn:
        assert db.one(conn, 'select title from games where id=%s', (game['id'],))['title'] == 'Original'


def test_dynamic_keys_and_steps():
    api = login(make_user())
    rejected(raw(api, 'PUT', '/me/input-bindings', {'keys': {BAD: 'CROSS'}}))
    api, _ = admin_api()
    path = f'/admin/consoles/{uuid4()}/launch-scripts/{uuid4()}'
    for payload in ({'steps': [BAD]}, {'steps': [], 'images': {BAD: 'value'}}):
        rejected(raw(api, 'PUT', path, payload))


@pytest.mark.parametrize('operation', ['one', 'all_', 'insert', 'update', 'update_empty'])
def test_sql_parameters_and_rollback(operation):
    with pytest.raises(AppError) as exc:
        with db.tx() as conn:
            db.insert(conn, 'games', {'slug': 'rolled-back', 'title': 'Original'})
            if operation in ('one', 'all_'):
                getattr(db, operation)(conn, 'select %s::text', (BAD,))
            elif operation == 'insert':
                db.insert(conn, 'games', {'slug': 'bad', 'title': BAD})
            elif operation == 'update':
                db.update(conn, 'games', uuid4(), {'title': BAD})
            else:
                db.update(conn, 'games', BAD, {})
    assert exc.value.status == 422
    with db.tx() as conn:
        assert db.one(conn, "select id from games where slug='rolled-back'") is None


def test_valid_unicode_preserved():
    text = 'Ação 日本語 😀'
    api, _ = admin_api()
    with db.tx() as conn:
        game = db.insert(conn, 'games', {'slug': 'unicode', 'title': 'Original'})
    response = raw(api, 'PATCH', f"/admin/games/{game['id']}", {'title': text})
    assert response.status_code == 200
    with db.tx() as conn:
        assert db.one(conn, 'select title from games where id=%s', (game['id'],))['title'] == text


@pytest.mark.parametrize('value', [BAD, {BAD: 'valid'}, {'nested': [0, {'text': BAD}]},
                                  '\udfff', ('valid', BAD)])
def test_recursive_helper(value):
    with pytest.raises(AppError) as exc:
        validate_text(value)
    assert exc.value.message == INVALID_TEXT_MESSAGE
    assert exc.value.status == 422


def test_helper_preserves_valid_pairs_and_shared_objects():
    value = json.loads('{"emoji": "\\ud83d\\ude00"}')
    validate_text(value)
    assert value == {'emoji': '😀'}
    cycle = [value]
    cycle.append(cycle)
    validate_text(cycle)


@pytest.mark.parametrize('kind', ['Json', 'Jsonb'])
def test_wrapped_sql_json(kind):
    from psycopg.types import json as pgjson
    with db.tx() as conn:
        with pytest.raises(AppError):
            db.one(conn, 'select %s::jsonb', (getattr(pgjson, kind)({BAD: ['value']}),))
        assert db.one(conn, 'select 1 as n')['n'] == 1


@pytest.mark.parametrize('kind', ['message', 'field', 'validation_loc', 'unicode', 'tx_unicode'])
def test_error_handlers_never_echo_and_rollback(kind, caplog):
    from fastapi import FastAPI
    from fastapi.exceptions import RequestValidationError
    from fastapi.testclient import TestClient
    from app.main import app

    isolated = FastAPI(exception_handlers=app.exception_handlers)

    @isolated.post('/error')
    def error():
        if kind == 'message':
            raise AppError(400, 'bad', BAD)
        if kind == 'field':
            raise AppError(400, 'bad', 'Invalid', {'fields': {BAD: BAD}})
        if kind == 'validation_loc':
            raise RequestValidationError([{'loc': ('body', BAD), 'type': 'missing', 'msg': BAD}])
        if kind == 'tx_unicode':
            with db.tx() as conn:
                db.insert(conn, 'games', {'slug': 'handler-rollback', 'title': 'Original'})
                db.after_commit(conn, lambda: pytest.fail('Executou ação após rollback'))
                BAD.encode('utf-8')
        BAD.encode('utf-8')

    rejected(TestClient(isolated).post('/error'))
    assert 'Privado' not in caplog.text
    with db.tx() as conn:
        assert db.one(conn, "select id from games where slug='handler-rollback'") is None


@pytest.mark.parametrize('content_type', ['application/json', 'application/problem+json'])
def test_untyped_json_boundary_and_parse_cache(content_type):
    from fastapi import Depends, FastAPI, Request
    from fastapi.testclient import TestClient
    from app.core.json_validation import validate_json_text
    from app.main import app

    isolated = FastAPI(dependencies=[Depends(validate_json_text)], exception_handlers=app.exception_handlers)

    @isolated.patch('/dict')
    async def patch(body: dict, request: Request):
        # A dependência e FastAPI compartilham o objeto JSON decodificado.
        assert await request.json() is request._json
        return body

    client = TestClient(isolated)
    headers = {'content-type': content_type}
    rejected(client.patch('/dict', content=json.dumps({'nested': [{BAD: 'valid'}]}).encode('ascii'), headers=headers))
    valid = {'text': 'Ação 😀'}
    response = client.patch('/dict', content=json.dumps(valid).encode('ascii'), headers=headers)
    assert response.status_code == 200
    assert response.json() == valid
