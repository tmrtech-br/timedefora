"""CARD 533 / SEC-04: a API acessada direto (sem o proxy Next) envia cabeçalhos de segurança. Sem banco."""
import pytest
from fastapi.testclient import TestClient

from app import main

CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
PERMISSIONS = 'camera=(), microphone=(), geolocation=()'


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, '_maintenance_status', lambda: None)
    return TestClient(main.app)


@pytest.mark.parametrize('path', ['/', '/nao-existe', '/media/nao-existe.png'])
def test_direct_api_responses_carry_security_headers(client, path):
    response = client.get(path)
    assert response.headers['content-security-policy'] == CSP
    assert response.headers['permissions-policy'] == PERMISSIONS
    assert response.headers['x-content-type-options'] == 'nosniff'


def test_media_redirect_is_unchanged_and_carries_headers(client):
    response = client.get('/media', follow_redirects=False)
    assert response.status_code == 307
    assert response.headers['location'].endswith('/media/')
    assert response.headers['content-security-policy'] == CSP


def test_local_swagger_is_not_blocked_by_the_api_csp(client):
    if not main.app.docs_url:
        pytest.skip('docs desativados neste ambiente')
    response = client.get(main.app.docs_url)
    assert response.status_code == 200
    assert 'content-security-policy' not in response.headers
    assert response.headers['permissions-policy'] == PERMISSIONS
