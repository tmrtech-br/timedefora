"""CONF-07: HTTP authorization and health failures without external services."""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import main
from app.core.deps import Principal


@pytest.fixture
def health_client(monkeypatch):
    @contextmanager
    def connection():
        yield SimpleNamespace(execute=lambda query: None)

    monkeypatch.setattr(main, 'get_pool', lambda: SimpleNamespace(connection=connection))
    monkeypatch.setattr(main, '_maintenance_status', lambda: {'state': 'off'})
    monkeypatch.setattr(main.settings, 'payment_provider', 'simulated')
    monkeypatch.setattr(main.settings, 'email_provider', 'dev')
    monkeypatch.setattr(main.settings, 'require_admin_mfa', True)
    return TestClient(main.app)


MINIMUM = {'status': 'ok', 'database': True, 'payments_simulated': True}


@pytest.mark.parametrize('env', ['production', 'commercial', 'comercial', ' Production ',
                                 'staging', 'development', 'test', '', 'unknown'])
def test_public_health_is_minimal_in_any_env(health_client, monkeypatch, env):
    monkeypatch.setattr(main.settings, 'env', env)
    monkeypatch.setattr(main.settings, 'health_public_details', False)
    response = health_client.get('/health')
    assert response.status_code == 200
    assert response.json() == MINIMUM
    assert response.headers['cache-control'] == 'no-store'


@pytest.mark.parametrize('env', ['development', 'dev', 'local', 'test', 'qa', ' Test '])
def test_local_opt_in_exposes_diagnostics_for_test_guards(health_client, monkeypatch, env):
    monkeypatch.setattr(main.settings, 'env', env)
    monkeypatch.setattr(main.settings, 'health_public_details', True)
    assert health_client.get('/health').json() == {
        **MINIMUM, 'env': env, 'payment_provider': 'simulated', 'email_provider': 'dev',
        'gamebridge_contract': main.CONTRACT_VERSION, 'real_consoles_validated': False}


@pytest.mark.parametrize('env', ['staging', 'production', 'commercial', '', 'unknown'])
def test_opt_in_is_ignored_outside_local_envs(health_client, monkeypatch, env):
    monkeypatch.setattr(main.settings, 'env', env)
    monkeypatch.setattr(main.settings, 'health_public_details', True)
    assert health_client.get('/health').json() == MINIMUM


@pytest.mark.parametrize('role,enabled,verified,status', [
    (None, False, False, 401), ('customer', True, True, 403),
    ('operator', True, True, 403), ('admin', False, False, 403),
    ('admin', True, False, 403), ('admin', True, True, 200),
    ('superadmin', True, True, 200),
])
@pytest.mark.parametrize('env', ['staging', 'production'])
def test_diagnostics_admin_authorization(health_client, monkeypatch, role, enabled, verified, status, env):
    monkeypatch.setattr(main.settings, 'env', env)
    principal = None if role is None else Principal(
        'actor', 'session', 'test', 'Test', 'test@example.invalid', 'active', True,
        roles={role}, mfa_enabled=enabled, mfa_verified=verified)
    monkeypatch.setattr(main, 'load_principal', lambda token: principal)
    if role:
        health_client.cookies.set(main.SESSION_COOKIE, 'synthetic')
    response = health_client.get('/admin/health')
    assert response.status_code == status
    if status == 200:
        assert response.json()['env'] == env
        assert response.json()['payment_provider'] == 'simulated'


def test_database_failure_is_sanitized_and_maintenance_exempt(health_client, monkeypatch):
    monkeypatch.setattr(main.settings, 'env', 'production')
    def fail():
        raise RuntimeError('synthetic-private-connection-detail')
    monkeypatch.setattr(main, 'get_pool', fail)
    monkeypatch.setattr(main, '_maintenance_status', lambda: pytest.fail('health consulted maintenance'))
    response = health_client.get('/health')
    assert response.status_code == 200
    assert response.json() == {'status': 'degraded', 'database': False, 'payments_simulated': True}
    assert 'synthetic-private' not in response.text


def test_diagnostics_respects_explicit_permission_denial(health_client, monkeypatch):
    principal = Principal(
        'actor', 'session', 'test', 'Test', 'test@example.invalid', 'active', True,
        roles={'admin'}, mfa_enabled=True, mfa_verified=True,
        permissions={'action:GET:/admin/health': False})
    monkeypatch.setattr(main, 'load_principal', lambda token: principal)
    health_client.cookies.set(main.SESSION_COOKIE, 'synthetic')
    assert health_client.get('/admin/health').status_code == 403


def test_real_provider_warning_boolean_stays_accurate(health_client, monkeypatch):
    monkeypatch.setattr(main.settings, 'env', 'production')
    monkeypatch.setattr(main.settings, 'payment_provider', 'mercadopago')
    assert health_client.get('/health').json() == {
        'status': 'ok', 'database': True, 'payments_simulated': False}
