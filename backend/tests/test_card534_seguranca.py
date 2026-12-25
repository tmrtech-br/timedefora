"""Card 534 (SEC-07 e SEC-08): limpeza dos cookies no logout e cabeçalhos das recusas antecipadas."""
from http.cookies import SimpleCookie

import pytest

from app.config import settings

from conftest import Api, make_user


def _cookies(response) -> dict:
    jar = {}
    for header in response.headers.get_list('set-cookie'):
        parsed = SimpleCookie()
        parsed.load(header)
        jar.update(parsed)
    return jar


@pytest.mark.parametrize('secure,domain', [(True, None), (True, 'timedefora.test'), (False, None)])
def test_logout_apaga_cookies_com_os_mesmos_atributos_do_login(monkeypatch, secure, domain):
    monkeypatch.setattr(settings, 'cookie_secure', secure)
    monkeypatch.setattr(settings, 'cookie_domain', domain)
    user = make_user('card534_logout', password='SenhaForte123')
    api = Api()
    login = api.post('/auth/login', json={'email': user['email'], 'password': 'SenhaForte123'})
    assert login.status_code == 200
    created = _cookies(login)

    # Sem sessão também limpa: é o caso reproduzido no site.
    removed = _cookies(Api().post('/auth/logout'))

    for name in ('lp_session', 'lp_csrf'):
        assert removed[name]['max-age'] == '0'
        for attribute in ('secure', 'httponly', 'samesite', 'path', 'domain'):
            assert removed[name][attribute] == created[name][attribute], (name, attribute)


@pytest.mark.parametrize('headers,code', [
    ({'Origin': 'https://evil.example'}, 'bad_origin'),
    ({'X-CSRF-Token': 'errado'}, 'csrf'),
])
def test_recusa_antecipada_tem_no_store_e_request_id(monkeypatch, headers, code):
    monkeypatch.setattr(settings, 'cookie_secure', True)
    api = Api()
    api.c.cookies.set('lp_session', 'token-qualquer')

    response = api.c.post('/auth/logout', headers={**headers, 'X-Request-ID': 'card534-rid'})

    assert response.status_code == 403
    assert response.json()['code'] == code
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-request-id'] == 'card534-rid'
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert response.headers['strict-transport-security'] == 'max-age=31536000; includeSubDomains'
    assert 'access-control-allow-origin' not in response.headers
