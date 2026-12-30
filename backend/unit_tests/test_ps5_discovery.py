"""MEL-0068 etapa 2: somente dados sintéticos, sem rede/banco/cofre reais."""
import copy
import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.core import security
from app.core.errors import AppError
from app.services import ps5_discovery as service


@pytest.fixture(autouse=True)
def _guard_de_console_de_proprietario_fora_do_escopo(monkeypatch):
    """Estes testes exercitam serviços/rotas de conexão em consoles com dono; o guard do card 396 tem testes próprios."""
    from app.routers import admin as admin_routes
    monkeypatch.setattr(admin_routes, '_deny_owner_console', lambda *a, **k: None)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(security.settings, 'secret_key', 'synthetic-discovery-key')
    state = SimpleNamespace(depth=0, enabled=True, calls=[], devices=[{
        'name': 'Sala', 'platform': 'PS5', 'remoteplay_enabled': True, 'duid': 'ab' * 32}],
        console={'id': 'console', 'owner_user_id': 'owner', 'platform_code': 'PS5', 'physical_device_id': 'physical',
                 'agent_id': None, 'requested_account': None, 'configured_account': None},
        account={'id': 'account', 'owner_user_id': 'owner', 'account_id': 'sony-private',
                 'status': 'linked', 'agent_id': None, 'agent_action': None,
                 'credentials_enc': security.encrypt(json.dumps({'access_token': 'private-token', 'expires_at': 99999999999})),
                 'updated_at': 'revision'})

    @contextmanager
    def tx():
        state.depth += 1
        try:
            yield object()
        finally:
            state.depth -= 1

    def one(conn, sql, args):
        if 'from consoles' in sql:
            return copy.deepcopy(state.console)
        if 'from psn_accounts' in sql:
            return copy.deepcopy(state.account)
        return {'endpoint_url': 'https://agent.invalid', 'outbound_token_enc': security.encrypt('agent-secret'), 'is_simulated': False}

    def guard(conn, announcement):
        if not state.enabled:
            raise AppError(409, 'ps5_psn_disabled', 'Desativado.')
        assert announcement['capabilities'] == ['ps5_psn_v1']

    def server(credentials):
        assert state.depth == 0
        state.calls.append('server')
        return copy.deepcopy(state.devices), None

    def agent(target, suffix, method='POST'):
        assert state.depth == 0
        state.calls.append((suffix, method))
        return {'capabilities': ['ps5_psn_v1']} if method == 'GET' else {'devices': copy.deepcopy(state.devices)}

    monkeypatch.setattr(service, 'tx', tx)
    monkeypatch.setattr(service, 'one', one)
    monkeypatch.setattr(service, 'require_ps5_psn', guard)
    monkeypatch.setattr(service, '_server_devices', server)
    monkeypatch.setattr(service, '_agent_request', agent)
    return state


def discover(owner='owner'):
    return service.discover('console', 'account', owner_user_id=owner)


def test_form_agent_breaks_unsaved_console_deadlock(env):
    env.account['agent_id'] = 'agent'
    result = service.discover('console', 'account', agent_id='agent')
    option = result['options'][0]['option_id']
    assert service.resolve_option(option, 'console', 'account', agent_id='agent') == 'ab' * 32
    assert env.console['agent_id'] is None


@pytest.mark.parametrize('case', ['account_agent', 'owner', 'owner_agent'])
def test_form_agent_does_not_expand_authority(env, case):
    env.account['agent_id'] = 'agent'
    if case == 'owner':
        env.account['owner_user_id'] = 'other'
    with pytest.raises(AppError):
        service.discover('console', 'account', agent_id='other' if case == 'account_agent' else 'agent',
                         owner_user_id='owner' if case == 'owner_agent' else None)
    assert not env.calls


def test_form_agent_still_detects_concurrent_saved_agent_change(env, monkeypatch):
    env.account['agent_id'] = 'agent'
    def changed(credentials):
        env.console['agent_id'] = 'changed'
        return env.devices, None
    monkeypatch.setattr(service, '_server_devices', changed)
    with pytest.raises(AppError):
        service.discover('console', 'account', agent_id='agent')


def test_opaque_option_and_resolver(env, caplog):
    result = discover()
    option = result['options'][0]
    assert set(option) == {'name', 'platform', 'remoteplay_enabled', 'option_id'}
    assert service.resolve_option(option['option_id'], 'console', 'account', owner_user_id='owner') == 'ab' * 32
    for secret in ('ab' * 32, 'sony-private', 'private-token', 'duid', 'account_id'):
        assert secret not in json.dumps(result) + caplog.text


@pytest.mark.parametrize('target,field,value', [
    ('console', 'owner_user_id', 'other'), ('account', 'owner_user_id', 'other'),
    ('console', 'configured_account', 'other'), ('console', 'requested_account', 'other'),
    ('account', 'status', 'disabled'), ('console', 'platform_code', 'PS4'),
    ('account', 'agent_id', 'other-agent'),
])
def test_crossed_context_rejected_before_network(env, target, field, value):
    getattr(env, target)[field] = value
    with pytest.raises(AppError):
        discover()
    assert not env.calls


def test_flag_off_does_not_consult_external_service(env):
    env.enabled = False
    with pytest.raises(AppError) as exc:
        discover()
    assert exc.value.code == 'ps5_psn_disabled'
    assert not env.calls


@pytest.mark.parametrize('transferred', [False, True])
def test_source_before_and_after_transfer(env, transferred):
    env.console['agent_id'] = env.account['agent_id'] = 'agent'
    if transferred:
        env.account['credentials_enc'] = None
    discover()
    assert ('/v1/psn/accounts/account/devices', 'POST') in env.calls if transferred else 'server' in env.calls
    assert all('import' not in str(call) for call in env.calls)


def test_empty_list(env):
    env.devices = []
    assert discover() == {'options': []}


def test_duplicate_names_are_distinct_options(env):
    env.devices.append({**env.devices[0], 'duid': 'cd' * 32})
    options = discover()['options']
    assert [d['name'] for d in options] == ['Sala', 'Sala']
    assert len({d['option_id'] for d in options}) == 2


@pytest.mark.parametrize('duid', ['ab' * 16, 'ab' * 64, 'x' * 64, '', None])
def test_incompatible_format_never_usable(env, duid):
    env.devices[0]['duid'] = duid
    option = discover()['options'][0]
    assert option['option_id'] is None
    assert option['reason'] == 'Formato de console incompatível.'


def test_remote_play_disabled(env):
    env.devices[0]['remoteplay_enabled'] = False
    assert discover()['options'][0]['option_id'] is None


@pytest.mark.parametrize('change', ['expired', 'tampered', 'owner', 'account', 'console', 'sony', 'relogin'])
def test_invalid_options_are_rejected(env, monkeypatch, change):
    monkeypatch.setattr(service.time, 'time', lambda: 1000)
    option = discover()['options'][0]['option_id']
    cid, aid, owner = 'console', 'account', 'owner'
    if change == 'expired':
        monkeypatch.setattr(service.time, 'time', lambda: 1301)
    elif change == 'tampered':
        option = ('A' if option[0] != 'A' else 'B') + option[1:]
    elif change == 'owner':
        owner = 'other'
    elif change == 'account':
        aid = 'other'
    elif change == 'console':
        cid = 'other'
    elif change == 'sony':
        env.account['account_id'] = 'other'
    else:
        env.account['updated_at'] = 'new-revision'
    with pytest.raises(AppError):
        service.resolve_option(option, cid, aid, owner_user_id=owner)


def test_context_revalidated_after_external_call(env, monkeypatch):
    def changed(credentials):
        assert env.depth == 0
        env.account['owner_user_id'] = 'other'
        return env.devices, None
    monkeypatch.setattr(service, '_server_devices', changed)
    with pytest.raises(AppError) as exc:
        discover()
    assert exc.value.status == 404


def test_external_error_is_sanitized(env, monkeypatch, caplog):
    def fail(credentials):
        raise RuntimeError('ab' * 32 + ' private-token sony-private')
    monkeypatch.setattr(service, '_server_devices', fail)
    with pytest.raises(AppError) as exc:
        discover()
    assert exc.value.__suppress_context__
    assert all(s not in str(exc.value) + caplog.text for s in ('ab' * 32, 'private-token', 'sony-private'))


@pytest.mark.parametrize('role,path,allowed', [
    ('admin', 'admin', True), ('superadmin', 'admin', True),
    ('operator', 'admin', False), ('owner', 'admin', False),
    ('owner', 'owner', True), ('operator', 'owner', False), ('admin', 'owner', False),
])
@pytest.mark.parametrize('enrolled', [True, False])
@pytest.mark.parametrize('form_agent', [None, '00000000-0000-0000-0000-000000000003'])
def test_routes_enforce_roles(env, monkeypatch, role, path, allowed, enrolled, form_agent):
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient
    from app.core.deps import Principal, current_user
    from app.routers import admin, owner
    app = FastAPI()
    app.include_router(admin.router)
    app.include_router(owner.router)
    principal = Principal('owner', 'session', 'synthetic', '', '', 'active', True,
                          roles={role}, mfa_enabled=True, mfa_verified=True)
    app.dependency_overrides[current_user] = lambda: principal
    def execute(sql, args=None):
        if 'pg_advisory_xact_lock_shared' in sql:
            assert args == (owner.owner_terms.LOCK_ID,)
            row = None
        elif 'from policy_acceptances' in sql:
            assert args == ('owner', 'synthetic-policy')
            assert "context='owner_enrollment'" in sql
            row = {'accepted': True} if enrolled else None
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchone=lambda: row)
    @contextmanager
    def owner_tx():
        yield SimpleNamespace(execute=execute)
    monkeypatch.setattr(owner, 'tx', owner_tx)
    monkeypatch.setattr(owner.owner_terms, 'get_settings', lambda conn: {'owner_terms_v21_enabled': False})
    monkeypatch.setattr(owner.owner_terms, 'document', lambda conn: {'id': 'synthetic-policy', 'version': '2.3'})
    allowed = allowed and (path != 'owner' or enrolled)
    calls = []
    monkeypatch.setattr(service, 'discover', lambda *args, **kwargs: calls.append(kwargs) or {'options': []})

    @app.exception_handler(AppError)
    async def error(request: Request, exc: AppError):
        return JSONResponse({'code': exc.code}, status_code=exc.status)

    with TestClient(app) as client:
        response = client.post(f'/{path}/consoles/00000000-0000-0000-0000-000000000001/ps5-options',
                               json={'account_id': '00000000-0000-0000-0000-000000000002', 'agent_id': form_agent})
    assert response.status_code == (200 if allowed else 403)
    assert len(calls) == int(allowed)
    if allowed:
        from uuid import UUID
        expected = {'owner_user_id': 'owner'} if path == 'owner' else {}
        if form_agent:
            expected['agent_id'] = UUID(form_agent)
        assert calls == [expected]


def test_admin_existing_write_permission_is_required(env, monkeypatch):
    from app.core.deps import Principal
    from app.routers import admin
    principal = Principal('admin', 'session', '', '', '', 'active', True, roles={'admin'},
                          mfa_enabled=True, mfa_verified=True,
                          permissions={'action:PUT:/admin/consoles/{cid}/connection': False})
    with pytest.raises(AppError) as exc:
        admin.discover_ps5_options('console', SimpleNamespace(account_id='account'), principal)
    assert exc.value.status == 403
    assert env.calls == []


def test_actual_server_parser_and_transport(env, monkeypatch, caplog):
    import httpx
    import logging
    # Desfaz só os mocks do transporte; banco continua sintético.
    monkeypatch.undo()
    monkeypatch.setattr(security.settings, 'secret_key', 'synthetic-discovery-key')
    calls = []
    original_async_client = httpx.AsyncClient

    def handler(request):
        calls.append(request)
        assert request.headers['authorization'] == 'Bearer private-token'
        return httpx.Response(200, json={'clients': [{'duid': 'ab' * 32, 'device': {
            'name': 'Sala', 'enabledFeatures': ['remotePlay']}}]})

    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original_async_client(
        **{**kw, 'transport': httpx.MockTransport(handler)}))
    caplog.set_level(logging.DEBUG)
    devices, refreshed = service._server_devices(security.encrypt(json.dumps({
        'access_token': 'private-token', 'expires_at': 99999999999})))
    assert devices == [{'platform': 'PS5', 'duid': 'ab' * 32, 'name': 'Sala', 'remoteplay_enabled': True}]
    assert refreshed is None and len(calls) == 1
    assert not any(r.name == 'httpx' or r.name.startswith('httpcore') for r in caplog.records)
    assert all(secret not in caplog.text for secret in ('private-token', 'ab' * 32, 'sony-private'))


def test_actual_agent_transport_does_not_log_identifiers(env, monkeypatch, caplog):
    import httpx
    import logging
    monkeypatch.undo()
    original_client = httpx.Client
    def handler(request):
        assert request.headers['authorization'] == 'Bearer agent-secret'
        return httpx.Response(200, json={'devices': []})
    monkeypatch.setattr(httpx, 'Client', lambda **kw: original_client(**{**kw, 'transport': httpx.MockTransport(handler)}))
    caplog.set_level(logging.DEBUG)
    assert service._agent_request(('https://agent.invalid', 'agent-secret'),
                                  '/v1/psn/accounts/private-account/devices') == {'devices': []}
    assert 'private-account' not in caplog.text and 'agent-secret' not in caplog.text


@pytest.mark.parametrize('change', ['transfer', 'agent', 'sony', 'credential', 'disabled', 'flag'])
def test_concurrent_change_discards_discovery(env, monkeypatch, change):
    def changed(credentials):
        assert env.depth == 0
        if change == 'transfer':
            env.account['credentials_enc'] = None
        elif change == 'agent':
            env.console['agent_id'] = 'other'
        elif change == 'sony':
            env.account['account_id'] = 'other'
        elif change == 'credential':
            env.account['credentials_enc'] = security.encrypt('{}')
        elif change == 'disabled':
            env.account['status'] = 'disabled'
        else:
            env.enabled = False
        return env.devices, None
    monkeypatch.setattr(service, '_server_devices', changed)
    with pytest.raises(AppError):
        discover()


@pytest.mark.parametrize('name', ['ab' * 32, 'sony-private', 'private-token', 'Sala private-token'])
def test_names_cannot_echo_identifiers(env, name):
    env.devices[0]['name'] = name
    assert discover()['options'][0]['name'] == 'PS5'


def test_noncanonical_option_rejected(env):
    option = discover()['options'][0]['option_id']
    with pytest.raises(AppError):
        service.resolve_option(option + '!', 'console', 'account', owner_user_id='owner')

@pytest.mark.parametrize('query_fails', [False, True])
def test_server_refresh_keeps_rotated_credentials_even_if_discovery_fails(env, monkeypatch, query_fails):
    import httpx
    monkeypatch.undo()
    monkeypatch.setattr(security.settings, 'secret_key', 'synthetic-discovery-key')
    original_sync, original_async = httpx.Client, httpx.AsyncClient
    def handler(request):
        if request.method == 'POST':
            return httpx.Response(200, json={'access_token': 'new-access', 'refresh_token': 'rotated-refresh', 'expires_in': 3600})
        assert request.headers['authorization'] == 'Bearer new-access'
        return httpx.Response(503 if query_fails else 200, json={'clients': []})
    monkeypatch.setattr(httpx, 'Client', lambda **kw: original_sync(**{**kw, 'transport': httpx.MockTransport(handler)}))
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original_async(**{**kw, 'transport': httpx.MockTransport(handler)}))
    credentials = security.encrypt(json.dumps({'access_token': 'expired', 'refresh_token': 'old-refresh', 'expires_at': 0}))
    if query_fails:
        with pytest.raises(Exception) as exc:
            service._server_devices(credentials)
        rotated = exc.value.credentials_enc
        assert 'rotated-refresh' not in str(exc.value)
    else:
        devices, rotated = service._server_devices(credentials)
        assert devices == []
    assert json.loads(security.decrypt(rotated))['refresh_token'] == 'rotated-refresh'


def test_agent_failure_never_echoes_message_or_body(env, monkeypatch, caplog):
    def failed(target, suffix, method='POST'):
        if method == 'GET':
            return {'capabilities': ['ps5_psn_v1']}
        raise AppError(422, 'sony-private', 'private-token ' + 'ab' * 32)
    monkeypatch.setattr(service, '_agent_request', failed)
    env.console['agent_id'] = env.account['agent_id'] = 'agent'
    env.account['credentials_enc'] = None
    with pytest.raises(AppError) as exc:
        discover()
    assert exc.value.code == 'ps5_discovery_failed'
    assert all(s not in str(exc.value) + caplog.text for s in ('sony-private', 'private-token', 'ab' * 32))


def test_missing_credentials_does_not_consult_sony(env):
    env.account['credentials_enc'] = None
    with pytest.raises(AppError) as exc:
        discover()
    assert exc.value.code == 'ps5_login_required'
    assert not env.calls


def test_agent_capability_required_before_sony(env, monkeypatch):
    from app.services.ps5_psn import require_ps5_psn
    monkeypatch.setattr(service, 'require_ps5_psn', require_ps5_psn)
    from app.services import ps5_psn
    monkeypatch.setattr(ps5_psn, 'get_settings', lambda conn: {'ps5_psn_enabled': True})
    env.console['agent_id'] = env.account['agent_id'] = 'agent'
    def old_agent(target, suffix, method='POST'):
        assert env.depth == 0
        assert method == 'GET'
        return {'capabilities': []}
    monkeypatch.setattr(service, '_agent_request', old_agent)
    with pytest.raises(AppError) as exc:
        discover()
    assert exc.value.code == 'ps5_psn_agent_incompatible'
    assert not env.calls

@pytest.mark.parametrize('query_fails', [False, True])
def test_rotated_credentials_are_saved_with_cas_after_revalidation(env, monkeypatch, query_fails):
    previous = env.account['credentials_enc']
    rotated = security.encrypt(json.dumps({'access_token': 'rotated-access', 'refresh_token': 'rotated-refresh'}))
    original_one = service.one
    writes = []
    def one(conn, sql, args):
        if sql.startswith('update psn_accounts'):
            assert env.depth == 1
            assert args == (rotated, 'account', previous)
            writes.append(args)
            env.account.update(credentials_enc=rotated, updated_at='new-revision')
            return copy.deepcopy(env.account)
        return original_one(conn, sql, args)
    def server(credentials):
        assert env.depth == 0
        if query_fails:
            raise service._RefreshedDiscoveryFailure(rotated)
        return env.devices, rotated
    monkeypatch.setattr(service, 'one', one)
    monkeypatch.setattr(service, '_server_devices', server)
    if query_fails:
        with pytest.raises(AppError) as exc:
            discover()
        assert exc.value.code == 'ps5_discovery_failed'
    else:
        token = discover()['options'][0]['option_id']
        assert service.resolve_option(token, 'console', 'account', owner_user_id='owner') == 'ab' * 32
    assert len(writes) == 1
    assert json.loads(security.decrypt(env.account['credentials_enc']))['refresh_token'] == 'rotated-refresh'
