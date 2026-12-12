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


@pytest.mark.parametrize('env', ['production', 'commercial', 'comercial', ' Production '])
@pytest.mark.parametrize('role', [None, 'customer', 'admin'])
def test_commercial_docs_disabled_for_every_role(client_for, env, role):
    client = client_for(env, role)
    for path in ('/docs', '/docs/oauth2-redirect', '/redoc', '/openapi.json',
                 '/api/docs', '/api/redoc', '/api/openapi.json'):
        assert client.get(path).status_code == 404, path


@pytest.mark.parametrize('env', ['development', 'staging'])
@pytest.mark.parametrize('role', [None, 'customer', 'admin'])
def test_noncommercial_docs_unchanged(client_for, env, role):
    client = client_for(env, role)
    assert client.get('/docs').status_code == 200
    response = client.get('/openapi.json')
    assert response.status_code == 200
    assert '/health' in response.json()['paths']
    assert client.get('/redoc').status_code == 404
