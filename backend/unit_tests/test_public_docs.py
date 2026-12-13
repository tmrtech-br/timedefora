"""CONF-03: public documentation policy, with no database or server startup."""
import importlib

import pytest
from fastapi.testclient import TestClient

from app import main
from app.core.deps import Principal


@pytest.fixture
def client_for(monkeypatch):
    original_env = main.settings.env

    def build(env, role):
        monkeypatch.setattr(main.settings, 'env', env)
        importlib.reload(main)
        monkeypatch.setattr(main, '_maintenance_status', lambda: {'state': 'off'})
        principal = None if role is None else Principal(
            'actor', 'session', 'test', 'Test', 'test@example.invalid', 'active', True,
            roles={role}, mfa_enabled=True, mfa_verified=True)
        monkeypatch.setattr(main, 'load_principal', lambda token: principal)
        client = TestClient(main.app)
        if role:
            client.cookies.set(main.SESSION_COOKIE, 'synthetic')
        return client

    yield build
    main.settings.env = original_env
    importlib.reload(main)


@pytest.mark.parametrize('env', ['staging', 'production', 'commercial', 'comercial',
                                 ' Production ', '', 'unknown', ' Staging '])
@pytest.mark.parametrize('role', [None, 'customer', 'admin'])
def test_public_docs_disabled_for_every_role(client_for, env, role):
    client = client_for(env, role)
    for path in ('/docs', '/docs/oauth2-redirect', '/redoc', '/openapi.json',
                 '/api/docs', '/api/redoc', '/api/openapi.json', '/api/docs/oauth2-redirect'):
        assert client.get(path).status_code == 404, path


@pytest.mark.parametrize('env', ['development', 'dev', 'local', 'test', ' Local '])
@pytest.mark.parametrize('role', [None, 'customer', 'admin'])
def test_local_docs_unchanged(client_for, env, role):
    client = client_for(env, role)
    assert client.get('/docs').status_code == 200
    response = client.get('/openapi.json')
    assert response.status_code == 200
    assert '/health' in response.json()['paths']
    assert client.get('/redoc').status_code == 404


@pytest.mark.parametrize('env', ['staging', 'production', 'commercial', '', 'unknown',
                                 'development', 'dev', 'local', 'test'])
def test_legitimate_routes_remain_available(client_for, monkeypatch, env):
    client = client_for(env, None)
    monkeypatch.setattr(main, '_health_diagnostics', lambda: {
        'status': 'ok', 'database': True, 'payments_simulated': True, 'env': env})
    assert client.get('/health').status_code == 200
    assert client.get('/net/ping').status_code == 204
    # Invalid input must still reach the existing login validation, without DB access.
    assert client.post('/auth/login', json={}).status_code == 422
    assert client.get('/me/session').json() == {'authenticated': False}
