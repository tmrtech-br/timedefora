"""MFA do titular reutiliza os serviços existentes, sem Sony ou banco real."""
import pytest
from contextlib import contextmanager
from types import SimpleNamespace

from app.core.deps import Principal
from app.core.errors import AppError
from app.routers import me, auth
from app.services.ps_app_link import require_mfa


@pytest.mark.parametrize('role', ['owner', 'operator', 'admin', 'superadmin', 'client'])
@pytest.mark.parametrize('operation', ['setup', 'confirm', 'disable', 'verify'])
def test_mfa_roles(monkeypatch, role, operation):
    p = Principal('user', 'session', 'test', 'Teste', 'test@example.invalid',
                  'active', True, roles={role})
    calls = []
    @contextmanager
    def no_streamer_transaction():
        yield object()
    monkeypatch.setattr(me, 'tx', no_streamer_transaction)
    monkeypatch.setattr(me, 'one', lambda conn, sql, args: None)
    service = {'setup': 'mfa_setup', 'confirm': 'mfa_confirm',
               'disable': 'mfa_disable', 'verify': 'mfa_verify_session'}[operation]
    monkeypatch.setattr(me.auth, service, lambda *args: calls.append(args) or
                        ({'secret': 'test-only', 'otpauth_uri': 'test-only'} if operation == 'setup' else []))
    def invoke():
        if operation == 'setup':
            return me.mfa_setup(p)
        route = auth.mfa_verify if operation == 'verify' else getattr(me, 'mfa_' + operation)
        return route(auth.CodeIn(code='123456'), p)
    if role == 'client':
        with pytest.raises(AppError) as exc:
            invoke()
        assert exc.value.code == 'forbidden'
        assert not calls
    else:
        invoke()
        assert calls == [('user', 'test') if operation == 'setup' else ('user', 'session', '123456')]


@pytest.mark.parametrize('enabled,verified,expected', [
    (False, False, 'mfa_setup_required'), (True, False, 'mfa_required'),
    (True, True, None),
])
def test_owner_link_requires_local_mfa(enabled, verified, expected):
    p = Principal('user', 'session', 'test', 'Teste', 'test@example.invalid',
                  'active', True, roles={'owner'}, mfa_enabled=enabled, mfa_verified=verified)
    if expected:
        with pytest.raises(AppError) as exc:
            require_mfa(p)
        assert exc.value.code == expected
    else:
        assert require_mfa(p) is p


@pytest.mark.parametrize('role', ['owner', 'operator', 'admin', 'superadmin', 'client'])
@pytest.mark.parametrize('enabled', [False, True])
def test_login_requests_factor_for_owner_and_staff(monkeypatch, role, enabled):
    service = me.auth
    user = dict(id='user', status='active', locked_until=None, password_hash='test-hash')
    def execute(sql, params=()):
        if 'select * from users' in sql:
            value = user
        elif 'from mfa_factors' in sql:
            assert 'ra.revoked_at is null' in sql
            assert 'f.disabled_at is null' in sql and 'f.confirmed_at is not null' in sql
            value = {'exists': True} if enabled and role in params[0] else None
        else:
            value = {'exists': True}
        return SimpleNamespace(fetchone=lambda: value)
    @contextmanager
    def connection(**kwargs):
        yield SimpleNamespace(execute=execute)
    monkeypatch.setattr(service, 'get_pool', lambda: SimpleNamespace(connection=connection))
    monkeypatch.setattr(service, 'tx', connection)
    monkeypatch.setattr(service.security, 'rate_limit', lambda *args: None)
    monkeypatch.setattr(service.security, 'verify_password', lambda *args: True)
    monkeypatch.setattr(service, 'create_session', lambda *args: 'token')
    assert service.login('test@example.invalid', 'test-password', '127.0.0.1', 'test')[2] == (
        enabled and role != 'client')


def test_streamer_mfa_verification_and_unlinked_denial(monkeypatch):
    @contextmanager
    def connection():
        yield object()
    state = {'linked': True}
    def lookup(conn, sql, args):
        assert "status<>'archived'" in sql and args == ('user',)
        return {'ok': True} if state['linked'] else None
    monkeypatch.setattr(me, 'tx', connection)
    monkeypatch.setattr(me, 'one', lookup)
    calls = []
    monkeypatch.setattr(me.auth, 'mfa_verify_session', lambda *args: calls.append(args))
    p = Principal('user', 'session', 'test', 'Teste', 'test@example.invalid', 'active', True, roles={'client'})
    assert auth.mfa_verify(auth.CodeIn(code='123456'), p) == {'ok': True}
    assert calls == [('user', 'session', '123456')]
    state['linked'] = False
    with pytest.raises(AppError) as exc:
        auth.mfa_verify(auth.CodeIn(code='123456'), p)
    assert exc.value.code == 'forbidden'
    p.mfa_enabled = True
    assert auth.mfa_verify(auth.CodeIn(code='123456'), p) == {'ok': True}
    monkeypatch.setattr(me.auth, 'mfa_disable', lambda *args: calls.append(('disabled', *args)))
    me.mfa_disable(auth.CodeIn(code='123456'), p)
    assert calls[-1] == ('disabled', 'user', 'session', '123456')
