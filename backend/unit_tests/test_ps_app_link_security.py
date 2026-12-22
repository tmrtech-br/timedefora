"""MEL-0074 P1: segurança isolada, sem Sony, agente ou banco real."""
from contextlib import contextmanager
from types import SimpleNamespace
from datetime import timedelta
from threading import Lock
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from app.core.deps import Principal
from app.core.errors import AppError
from app.routers import psn_accounts


def principal(roles=None, enabled=True, verified=True):
    return Principal('actor', 'session', 'test', 'Teste', 'test@example.invalid',
                     'active', True, roles=roles or {'admin'},
                     mfa_enabled=enabled, mfa_verified=verified)


def test_operator_listing_is_status_only(monkeypatch):
    @contextmanager
    def tx():
        yield object()
    monkeypatch.setattr(psn_accounts, 'tx', tx)
    def rows(conn, sql):
        # A projeção deve ocorrer também no SQL, antes da serialização.
        # psn_account_id no JOIN é necessário; não é um campo projetado.
        projection = ' '.join(sql.split()).split(' from ')[0]
        assert projection == ("select a.id, a.status, a.last_check_at, "
                              "coalesce(l.state,'incomplete') app_link_status")
        return [{'id': 'account', 'status': 'linked', 'last_check_at': None,
                 'app_link_status': 'incomplete'}]
    monkeypatch.setattr(psn_accounts, 'all_', rows)
    assert psn_accounts.list_accounts(principal({'operator'})) == [
        {'id': 'account', 'status': 'linked', 'last_check_at': None,
         'app_link_status': 'incomplete'}]


@pytest.mark.parametrize('enabled,verified,code', [
    (False, False, 'mfa_setup_required'), (False, True, 'mfa_setup_required'),
    (True, False, 'mfa_required'),
])
def test_link_mfa_ignores_global_switch(monkeypatch, enabled, verified, code):
    from app.config import settings
    from app.services import ps_app_link as service
    monkeypatch.setattr(settings, 'require_admin_mfa', False)
    with pytest.raises(AppError) as exc:
        service.require_mfa(principal(enabled=enabled, verified=verified))
    assert exc.value.code == code


@pytest.fixture
def env(monkeypatch):
    from app.core import security, timeutil
    from app.services import ps_app_link as service
    monkeypatch.setattr(security.settings, 'secret_key', 'synthetic-only-key')
    now = timeutil.now()
    state = SimpleNamespace(
        p=principal(), account_id=uuid4(), grants={}, rates=[], audits=[], verified=[], lock=Lock(),
        user={'id': 'actor', 'password_hash': security.hash_password('synthetic-password'),
              'roles': ['admin'], 'permissions': {}, 'deleted_at': None, 'status': 'active',
              'email_verified_at': now},
        session={'id': 'session', 'mfa_verified_at': now},
        factor={'id': 'factor', 'confirmed_at': now},
        account={'id': 'account', 'owner_user_id': 'actor', 'status': 'linked',
                 'updated_at': now, 'agent_action': None}, accepted=True,
        permission_state={'version': 1, 'profile_id': 'profile'}, profiles=[{'id': 'profile', 'version': 1}],
    )
    def execute(sql, args=None):
        if 'pg_advisory_xact_lock_shared' in sql:
            assert args == (service.owner_terms.LOCK_ID,)
            row = None
        elif 'from policy_acceptances' in sql:
            assert args == ('actor', 'synthetic-current-policy')
            assert "context='owner_enrollment'" in sql
            row = {'accepted': True} if state.accepted else None
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchone=lambda: row)
    state.conn = SimpleNamespace(execute=execute)
    monkeypatch.setattr(service.owner_terms, 'document', lambda conn: {'id': 'synthetic-current-policy'})
    @contextmanager
    def tx(actor=None):
        yield state.conn
    def one(conn, sql, args=None):
        if sql == 'select clock_timestamp() issued_at':
            return {'issued_at': timeutil.now()}
        if 'from users u' in sql:
            return state.user
        if 'from user_permissions' in sql:
            return state.permission_state
        if 'from auth_sessions' in sql:
            return state.session
        if 'from mfa_factors' in sql:
            return state.factor
        if 'from policy_acceptances' in sql:
            return {'exists': True} if state.accepted else None
        if 'from psn_accounts' in sql:
            return state.account
        if 'update ps_app_link_authorizations' in sql:
            assert 'consumed_at is null' in sql and 'expires_at>clock_timestamp()' in sql
            with state.lock:
                grant = state.grants.get(args[0])
                if not grant:
                    return None
                keys = ('actor_user_id', 'auth_session_id', 'psn_account_id', 'action', 'version', 'binding_hmac')
                if tuple(grant[k] for k in keys) != args[1:]:
                    return None
                if grant['used'] or grant['expires_at'] <= timeutil.now():
                    return None
                grant['used'] = True
                return {'id': 'grant'}
        raise AssertionError(sql)
    def insert(conn, table, data, returning):
        assert table == 'ps_app_link_authorizations'
        state.grants[data['token_hash']] = {**data, 'used': False}
        return {'id': 'grant'}
    original_verify = security.verify_password
    def verify(hashed, password):
        assert len(state.rates) >= 3
        state.verified.append(True)
        return original_verify(hashed, password)
    monkeypatch.setattr(service, 'tx', tx)
    monkeypatch.setattr(service, 'one', one)
    monkeypatch.setattr(service, 'all_', lambda *args: state.profiles)
    monkeypatch.setattr(service, 'insert', insert)
    monkeypatch.setattr(service, 'audit_event', lambda *args, **kwargs: state.audits.append((*args, kwargs)))
    monkeypatch.setattr(security, 'rate_limit', lambda *args: state.rates.append(args))
    monkeypatch.setattr(security, 'verify_password', verify)
    return state


def issue(env, **kwargs):
    from app.services import ps_app_link as service
    body = service.StartIn(password=kwargs.pop('password', 'synthetic-password'),
                           action=kwargs.pop('action', 'link'), version=kwargs.pop('version', service.VERSION))
    return service.start(env.p, env.account_id, body, **kwargs)


def consume(env, authorization, **kwargs):
    from app.services import ps_app_link as service
    return service.consume(env.conn, env.p, env.account_id, authorization,
                           kwargs.pop('action', 'link'), kwargs.pop('version', service.VERSION), **kwargs)


def test_password_authorization_and_replay(env, caplog):
    from app.core import security
    result = issue(env)
    assert set(result) == {'authorization', 'expires_at', 'version'}
    token = result['authorization']
    grant = env.grants[security.sha256(token)]
    assert token not in repr(env.grants) + repr(env.audits) + caplog.text
    assert 'synthetic-password' not in repr(env.grants) + repr(env.audits) + caplog.text
    assert consume(env, token) == 'grant'
    with pytest.raises(AppError, match='Autorização inválida'):
        consume(env, token)
    assert grant['used']
    assert [a[1] for a in env.audits] == ['psn.app_link.issued', 'psn.app_link.consumed', 'psn.app_link.app_link_invalid']


@pytest.mark.parametrize('missing', [False, True])
def test_wrong_or_missing_password_audited(env, missing):
    if missing:
        env.user['password_hash'] = None
    with pytest.raises(AppError) as exc:
        issue(env, password='private-wrong-password')
    assert exc.value.code == ('password_required' if missing else 'wrong_password')
    assert not env.grants
    assert 'private-wrong-password' not in repr(env.audits)


@pytest.mark.parametrize('change', ['actor', 'session', 'account', 'password', 'factor', 'mfa',
                                   'revision', 'owner', 'permission', 'role', 'logout', 'disabled_factor', 'expiry',
                                   'permission_version', 'profile_version'])
def test_grant_invalidated_by_security_context(env, change):
    from app.core import timeutil
    token = issue(env)['authorization']
    if change == 'actor': env.p.user_id = 'other'
    if change == 'session': env.p.session_id = 'other'
    if change == 'account': env.account_id = uuid4()
    if change == 'password': env.user['password_hash'] = 'new-hash'
    if change == 'factor': env.factor['id'] = 'new-factor'
    if change == 'mfa': env.session['mfa_verified_at'] = None
    if change == 'revision': env.account['updated_at'] += timedelta(seconds=1)
    if change == 'owner': env.account['owner_user_id'] = 'other'
    if change == 'permission': env.user['permissions']['level:admin'] = False
    if change == 'role': env.user['roles'] = ['operator']
    if change == 'logout': env.session = None
    if change == 'disabled_factor': env.factor = None
    if change == 'permission_version': env.permission_state['version'] += 1
    if change == 'profile_version': env.profiles[0]['version'] += 1
    if change == 'expiry':
        for grant in env.grants.values(): grant['expires_at'] = timeutil.now() - timedelta(seconds=1)
    with pytest.raises(AppError):
        consume(env, token)
    assert not any(g['used'] for g in env.grants.values())


@pytest.mark.parametrize('kwargs', [{'action': 'revoke'}, {'version': 'old'}, {'owner_scope': True}])
def test_grant_action_version_and_scope_bound(env, kwargs):
    token = issue(env)['authorization']
    with pytest.raises(AppError):
        consume(env, token, **kwargs)


@pytest.mark.parametrize('roles,owner,accepted', [(['operator'], 'actor', True),
    (['owner'], 'other', True), (['owner', 'operator'], 'actor', True), (['owner'], 'actor', False)])
def test_owner_scope_cannot_cross_accounts_or_impersonate(env, roles, owner, accepted):
    env.user['roles'], env.account['owner_user_id'], env.accepted = roles, owner, accepted
    with pytest.raises(AppError):
        issue(env, owner_scope=True)
    assert not env.verified and not env.grants


def test_owner_can_authorize_only_own_account(env):
    env.user['roles'] = ['owner']
    token = issue(env, owner_scope=True)['authorization']
    assert consume(env, token, owner_scope=True) == 'grant'


def test_rate_limit_precedes_password_and_is_audited(env, monkeypatch):
    from app.core import security
    from app.core.errors import too_many
    def limited(*args):
        raise too_many()
    monkeypatch.setattr(security, 'rate_limit', limited)
    with pytest.raises(AppError) as exc:
        issue(env)
    assert exc.value.status == 429
    assert not env.verified and not env.grants
    assert env.audits[-1][1] == 'psn.app_link.rate_limited'


def test_competing_consumers_only_one_succeeds(env):
    token = issue(env)['authorization']
    def run():
        try:
            return consume(env, token)
        except AppError:
            return 'rejected'
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: run(), range(2))) == ['grant', 'rejected']


@pytest.mark.parametrize('prefix', ['/admin/psn-accounts', '/owner/psn-accounts'])
def test_routes_inherit_csrf_without_exemption(monkeypatch, prefix):
    from fastapi.testclient import TestClient
    from app.main import app
    # Sem context manager: não iniciar lifespan, pool ou worker.
    client = TestClient(app)
    client.cookies.set('lp_session', 'synthetic-session')
    response = client.post(f'{prefix}/{uuid4()}/app-link/start', json={'password': 'private-password'})
    assert response.status_code == 403 and response.json()['code'] == 'csrf'
    assert 'private-password' not in response.text


def test_start_model_does_not_expose_password():
    from app.services import ps_app_link as service
    from pydantic import ValidationError
    body = service.StartIn(password='private-password', action='link', version=service.VERSION)
    assert 'private-password' not in repr(body) + body.model_dump_json()
    for data in ({}, {'password': ''}, {'password': 'x' * 129}, {'password': 'x', 'npsso': 'secret'}):
        with pytest.raises(ValidationError):
            service.StartIn(action='link', version=service.VERSION, **data)


def test_busy_security_row_fails_closed_with_sanitized_audit(env, monkeypatch):
    from psycopg.errors import LockNotAvailable
    from app.services import ps_app_link as service
    def busy(*args, **kwargs):
        raise LockNotAvailable('internal-private-detail')
    monkeypatch.setattr(service, 'one', busy)
    with pytest.raises(AppError) as exc:
        issue(env)
    assert exc.value.code == 'app_link_busy'
    assert 'internal-private-detail' not in repr(env.audits) + str(exc.value)
    assert not env.verified


def test_session_must_verify_current_factor(env):
    env.session['mfa_verified_at'] = env.factor['confirmed_at'] - timedelta(seconds=1)
    with pytest.raises(AppError) as exc:
        issue(env)
    assert exc.value.code == 'mfa_required'


@pytest.mark.parametrize('roles,status', [({'operator'}, 403), ({'admin'}, 200)])
def test_admin_endpoint_authentication_and_safe_response(env, monkeypatch, roles, status):
    from fastapi.testclient import TestClient
    from app import main
    from app.services import ps_app_link as service
    from app.services import psapp_flow
    monkeypatch.setattr(psapp_flow, 'tx', service.tx)
    monkeypatch.setattr(psapp_flow, 'require_enabled', lambda conn: None)
    env.p.roles = roles
    env.user['roles'] = list(roles)
    monkeypatch.setattr(main, 'load_principal', lambda _: env.p)
    monkeypatch.setattr(main, '_maintenance_status', lambda: {'state': 'inactive'})
    from app.routers import psn_accounts   # posse da conta usa o banco real; é testada na integração
    monkeypatch.setitem(main.app.dependency_overrides, psn_accounts._deny_owner_account, lambda: None)
    client = TestClient(main.app)
    client.cookies.set('lp_session', 'synthetic-session')
    client.cookies.set('lp_csrf', 'synthetic-csrf')
    response = client.post(f'/admin/psn-accounts/{env.account_id}/app-link/start',
                           headers={'x-csrf-token': 'synthetic-csrf'},
                           json={'password': 'synthetic-password', 'action': 'link', 'version': service.VERSION})
    assert response.status_code == status
    assert 'synthetic-password' not in response.text
    if status == 200:
        assert set(response.json()) == {'authorization', 'expires_at', 'version'}
        assert response.headers['cache-control'] == 'no-store'
    else:
        assert not env.grants


def test_revoke_is_distinct_and_allowed_for_disabled_account(env):
    env.account['status'] = 'disabled'
    token = issue(env, action='revoke')['authorization']
    assert consume(env, token, action='revoke') == 'grant'
