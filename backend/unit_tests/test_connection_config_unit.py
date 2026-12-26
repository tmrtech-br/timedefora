"""Etapa 4: contratos e operações isoladas, sem banco/rede reais."""
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID

import pytest
from pydantic import ValidationError
from app.core.errors import AppError
from app.routers import admin, owner

CID, AGENT, ACCOUNT, SELECTION = [UUID(int=n) for n in (1, 2, 3, 4)]


def test_admin_accepts_opaque_selection_and_expected_version():
    body = admin.ConnectionIn(method='remote_play_native', ps5_selection_id=SELECTION, expected_version=7)
    assert body.model_dump().get('ps5_selection_id') == SELECTION
    assert body.model_dump().get('expected_version') == 7


@pytest.mark.parametrize('field,value', [('agent_id', str(AGENT)), ('psn_device_uid', 'ab' * 32),
                                         ('psn_account_id', str(ACCOUNT))])
def test_owner_cannot_supply_privileged_fields(field, value):
    with pytest.raises(ValidationError):
        owner.ConnectionSettingsIn(**{field: value})


@pytest.fixture
def env(monkeypatch):
    from app.services import connection_config as service
    body = admin.ConnectionIn(method='remote_play_native', network_route='internet_psn',
                              agent_id=AGENT, psn_account_id=ACCOUNT)
    cfg = body.model_dump(exclude={'reason', 'expected_version', 'ps5_selection_id', 'ps5_option_id'})
    cfg.update(id='cfg', version=7, psn_device_uid=None)
    state = SimpleNamespace(service=service, depth=0, writes=[], sql=[], busy=None,
                            console={'id': CID, 'platform_code': 'PS4', 'owner_user_id': 'owner',
                                     'owner_approved_at': 'approved', 'owner_review_status': 'approved',
                                     'owner_onboarding_agent_id': AGENT, 'owner_requested_psn_account_id': ACCOUNT,
                                     'physical_device_id': 'physical', 'owner_pending': {}, 'deleted_at': None},
                            cfg=cfg, body=body,
                            account={'id': ACCOUNT, 'agent_id': AGENT, 'status': 'linked', 'owner_user_id': 'owner',
                                     'account_id': 'sony', 'agent_action': None})
    class Conn:
        def execute(self, sql, args=None):
            state.sql.append(sql)
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])
    @contextmanager
    def tx(*args):
        state.depth += 1
        try:
            yield Conn()
        finally:
            state.depth -= 1
    def one(conn, sql, args=None):
        state.sql.append(sql)
        if 'from consoles c' in sql: return state.console.copy()
        if 'from console_connection_configs' in sql:
            return None if 'select 1' in sql else state.cfg.copy()
        if 'from psn_accounts' in sql: return state.account.copy()
        if 'from console_agents' in sql: return {'is_simulated': False}
        if 'from game_sessions' in sql: return {'id': 'busy'} if state.busy == 'session' else None
        if 'from console_diagnostic_runs' in sql: return {'id': 'busy'} if state.busy == 'diagnostic' else None
        if 'from console_preparations' in sql: return {'id': 'busy'} if state.busy == 'preparation' else None
        return None
    monkeypatch.setattr(service, 'tx', tx)
    monkeypatch.setattr(service, 'one', one)
    monkeypatch.setattr(service, 'update', lambda conn, table, id, data: state.writes.append(data))
    monkeypatch.setattr(service, 'console_ref', lambda *a: None)
    monkeypatch.setattr(service, 'release_connection', lambda *a: None)
    monkeypatch.setattr(service, 'get_settings', lambda conn: {'ps5_psn_enabled': False})
    return state


def apply(env, **kwargs):
    return env.service.apply_connection(CID, env.body, SimpleNamespace(user_id='owner'), **kwargs)


def test_ps5_partial_save_stays_offline_and_unvalidated(env, monkeypatch):
    env.console['platform_code'] = 'PS5'
    monkeypatch.setattr(env.service, 'require_ps5_psn', lambda *a: None)
    monkeypatch.setattr(env.service.ps5_discovery, 'discover', lambda *a, **kw: pytest.fail('no discovery for partial save'))
    apply(env)
    saved = env.writes[0]
    assert saved['agent_id'] == AGENT and saved['psn_account_id'] == ACCOUNT
    assert saved['network_route'] == 'internet_psn'
    assert saved['connection_status'] == 'offline' and saved['validated_at'] is None
    assert saved['ps5_selection_id'] is None


def test_card359_cloud_confirmation_cannot_skip_remote_play_selection(env, monkeypatch):
    env.console['platform_code'] = 'PS5'
    env.body.ps5_cloud_option_id = 'private-cloud-option'
    env.body.ps5_cloud_confirmed = True
    monkeypatch.setattr(env.service, 'require_ps5_psn', lambda *a: None)
    with pytest.raises(AppError) as error:
        env.service._prepare_ps5(CID, env.body, None, None)
    assert error.value.code == 'ps5_selection_required'
    assert not env.writes


def test_owner_partial_proposal_is_rejected_and_cannot_be_applied(ps5):
    body = owner.ConnectionSettingsIn()
    with pytest.raises(AppError) as error:
        ps5.service.validate_proposal(object(), CID, ps5.console, body, ACCOUNT, 'owner')
    assert error.value.code == 'ps5_selection_required'
    assert not ps5.calls and not ps5.writes
    ps5.body.ps5_selection_id = None
    ps5.console['owner_pending'] = {'connection': {}}
    with pytest.raises(AppError) as error:
        apply(ps5, owner_user_id='owner', approved_proposal={})
    assert error.value.code == 'ps5_selection_required'
    assert not ps5.writes


@pytest.mark.parametrize('platform,route', [('PS4', 'internet_psn'), ('PS5', 'lan')])
def test_legacy_without_migration_075(env, platform, route):
    env.console['platform_code'] = platform
    env.body.network_route = route
    env.body.internal_host = '192.0.2.1'
    env.body.console_identifier = 'synthetic'
    apply(env)
    assert env.writes[0]['version'] == 8
    assert all('ps5_' not in sql for sql in env.sql)
    assert 'ps5_selection_id' not in env.writes[0]
    assert env.writes[0]['validated_at'] is None


def test_platform_console_and_account_null_owner_work(env):
    env.console['owner_user_id'] = env.account['owner_user_id'] = None
    apply(env)
    assert env.writes[0]['psn_account_id'] == ACCOUNT


def test_stale_version_cannot_apply(env):
    env.body.expected_version = 6
    with pytest.raises(AppError) as error: apply(env)
    assert error.value.code == 'connection_version_conflict'
    assert not env.writes


@pytest.mark.parametrize('busy', ['session', 'diagnostic', 'preparation'])
def test_reconfiguration_refuses_busy_console(env, busy):
    env.busy = busy
    env.body.console_identifier = 'changed'
    with pytest.raises(AppError): apply(env)
    assert not env.writes


@pytest.mark.parametrize('change', ['approval', 'agent', 'account', 'owner', 'proposal'])
def test_owner_application_rechecks_authority(env, change):
    pending = {'resolution': '720p'}
    env.console['owner_pending'] = {'connection': pending.copy()}
    if change == 'approval': env.console['owner_review_status'] = 'changes_pending'
    if change == 'agent': env.body.agent_id = UUID(int=99)
    if change == 'account': env.body.psn_account_id = UUID(int=99)
    if change == 'owner': env.console['owner_user_id'] = 'another'
    if change == 'proposal': env.console['owner_pending'] = {'connection': {'resolution': '1080p'}}
    with pytest.raises(AppError): apply(env, owner_user_id='owner', approved_proposal=pending)
    assert not env.writes


def test_disabled_ps5_refuses_before_discovery_or_new_schema(env, monkeypatch):
    env.console['platform_code'] = 'PS5'
    monkeypatch.setattr(env.service.ps5_discovery, 'discover', lambda *a, **kw: pytest.fail('network'))
    with pytest.raises(AppError) as error: apply(env)
    assert error.value.code == 'ps5_psn_disabled'
    assert all('ps5_' not in sql for sql in env.sql)
    assert not env.writes

@pytest.fixture
def ps5(env, monkeypatch):
    from app.services import ps5_psn
    env.console['platform_code'] = 'PS5'
    env.body.ps5_selection_id = SELECTION
    env.cfg['ps5_selection_id'] = SELECTION
    env.selection = dict(id=SELECTION, console_id=CID, psn_account_id=ACCOUNT,
                         physical_device_id='physical', owner_user_id='owner', invalidated_at=None,
                         device_identity_enc='synthetic-encrypted', revision=1)
    env.inventory = [{'option_id': 'fresh', 'remoteplay_enabled': True}]
    env.announcement = {'capabilities': ['ps5_psn_v1']}
    env.external_change = lambda: None
    env.calls = []
    original_one = env.service.one
    def one(conn, sql, args=None):
        if 'from ps5_console_selections' in sql:
            return env.selection.copy()
        return original_one(conn, sql, args)
    def request(*args):
        assert env.depth == 0
        env.calls.append('announcement')
        return env.announcement
    def discover(*args, **kwargs):
        assert env.depth == 0
        env.calls.append('inventory')
        env.external_change()
        return {'options': env.inventory}
    monkeypatch.setattr(env.service, 'one', one)
    monkeypatch.setattr(ps5_psn, 'get_settings', lambda conn: {'ps5_psn_enabled': True})
    monkeypatch.setattr(env.service, 'get_settings', lambda conn: {'ps5_psn_enabled': True})
    monkeypatch.setattr(env.service.security, 'decrypt', lambda value: 'ab' * 32)
    monkeypatch.setattr(env.service.ps5_discovery, '_context', lambda *a, **kw:
                        (env.console | {'agent_id': AGENT}, env.account))
    monkeypatch.setattr(env.service.ps5_discovery, '_agent_target', lambda *a: ('synthetic', 'synthetic'))
    monkeypatch.setattr(env.service.ps5_discovery, '_agent_request', request)
    monkeypatch.setattr(env.service.ps5_discovery, 'discover', discover)
    monkeypatch.setattr(env.service.ps5_discovery, 'resolve_option', lambda *a, **kw: 'ab' * 32)
    return env


@pytest.mark.parametrize('owner_id', ['owner', None])
def test_ps5_applies_only_opaque_reference_and_effective_quality(ps5, owner_id, caplog):
    ps5.console['owner_user_id'] = ps5.account['owner_user_id'] = ps5.selection['owner_user_id'] = owner_id
    result = apply(ps5)
    data = ps5.writes[0]
    assert data['psn_device_uid'] is None
    assert data['internal_host'] is None
    assert (data['resolution'], data['fps'], data['codec'], data['bitrate_kbps']) == ('720p', 30, 'h264', 6000)
    assert ps5.calls == ['announcement', 'inventory']
    assert 'ab' * 32 not in str(result) + str(data) + caplog.text


def test_owner_resaves_saved_ps5_without_discovery(ps5, monkeypatch):
    from unittest.mock import Mock
    from app.services import psapp_inventory
    refresh = Mock()
    monkeypatch.setattr(psapp_inventory, 'schedule_refresh', refresh)
    monkeypatch.setattr(ps5.service.ps5_discovery, 'discover', lambda *a, **kw: pytest.fail('unexpected discovery'))
    body = owner.ConnectionSettingsIn(ps5_selection_id=SELECTION, keep_awake_minutes=22)
    conn = object()
    result = ps5.service.validate_proposal(conn, CID, ps5.console, body, ACCOUNT, 'owner')
    assert result['ps5_selection_id'] == str(SELECTION)
    assert result['keep_awake_minutes'] == 22
    assert not ps5.calls
    refresh.assert_called_once_with(conn, ACCOUNT, CID)


@pytest.mark.parametrize('change', ['account', 'route', 'reference'])
def test_owner_saved_ps5_rejects_changed_context(ps5, change):
    body = owner.ConnectionSettingsIn(ps5_selection_id=SELECTION)
    account = ACCOUNT
    if change == 'account': account = UUID(int=99)
    if change == 'reference': body.ps5_selection_id = UUID(int=99)
    if change == 'route':
        body.network_route = 'lan'
        body.internal_host, body.console_identifier = '192.0.2.1', 'Sala'
    with pytest.raises(AppError):
        ps5.service.validate_proposal(object(), CID, ps5.console, body, account, 'owner')


@pytest.mark.parametrize('name', ['Sala', None])
def test_owner_reopens_saved_ps5_including_legacy_without_name(ps5, monkeypatch, name):
    monkeypatch.setattr(owner, 'tx', ps5.service.tx)
    monkeypatch.setattr(owner, 'owned_console', lambda *a, **kw: ps5.console.copy())
    monkeypatch.setattr(owner, 'one', ps5.service.one)
    monkeypatch.setattr(ps5.service.ps5_selection, 'one', lambda *a: {'id': SELECTION, 'display_name': name})
    result = owner.get_connection_settings(CID, SimpleNamespace(user_id='owner'))
    assert result['current']['ps5_selection_id'] == str(SELECTION)
    assert result['current']['ps5_display_name'] == name
    assert 'psn_account_id' not in result['current']
    assert 'device_identity_enc' not in str(result)


def test_owner_without_permission_cannot_read_saved_selection(env, monkeypatch):
    monkeypatch.setattr(owner, 'tx', env.service.tx)
    monkeypatch.setattr(owner, 'one', lambda *a: None)
    monkeypatch.setattr(env.service.ps5_selection, 'selection_summary', lambda *a: pytest.fail('unauthorized read'))
    with pytest.raises(AppError) as error:
        owner.get_connection_settings(CID, SimpleNamespace(user_id='other-owner'))
    assert error.value.status == 404


@pytest.mark.parametrize('field,value', [('invalidated_at', 'expired'), ('psn_account_id', UUID(int=90)),
    ('console_id', UUID(int=90)), ('physical_device_id', 'other'), ('owner_user_id', 'other')])
def test_ps5_rejects_stale_or_cross_context_selection_before_http(ps5, field, value):
    ps5.selection[field] = value
    with pytest.raises(AppError) as error: apply(ps5)
    assert error.value.code == 'ps5_selection_invalid'
    assert not ps5.calls and not ps5.writes


@pytest.mark.parametrize('change', ['version', 'account', 'agent', 'approval', 'selection', 'disabled'])
def test_ps5_rechecks_after_external_calls(ps5, monkeypatch, change):
    def mutate():
        if change == 'version': ps5.cfg['version'] += 1
        elif change == 'account': ps5.console['owner_requested_psn_account_id'] = UUID(int=99)
        elif change == 'agent': ps5.console['owner_onboarding_agent_id'] = UUID(int=99)
        elif change == 'approval': ps5.console['owner_review_status'] = 'changes_pending'
        elif change == 'selection': ps5.selection['invalidated_at'] = 'now'
        else:
            from app.services import ps5_psn
            monkeypatch.setattr(ps5_psn, 'get_settings', lambda conn: {'ps5_psn_enabled': False})
    ps5.external_change = mutate
    with pytest.raises(AppError): apply(ps5, owner_user_id='owner')
    assert not ps5.writes


@pytest.mark.parametrize('inventory', [[], [{'option_id': None, 'remoteplay_enabled': False}],
                                      [{'option_id': 'other', 'remoteplay_enabled': True}]])
def test_ps5_removed_disabled_or_different_device_refuses_apply(ps5, monkeypatch, inventory):
    ps5.inventory = inventory
    monkeypatch.setattr(ps5.service.ps5_discovery, 'resolve_option', lambda *a, **kw: 'cd' * 32)
    with pytest.raises(AppError) as error: apply(ps5)
    assert error.value.code == 'ps5_selection_invalid'
    assert not ps5.writes


def test_old_agent_refused_before_inventory(ps5):
    ps5.announcement = {'capabilities': []}
    with pytest.raises(AppError) as error: apply(ps5)
    assert error.value.code == 'ps5_psn_agent_incompatible'
    assert ps5.calls == ['announcement']
    assert not ps5.writes


def test_failed_announcement_does_not_expose_upstream_error(ps5, monkeypatch):
    def fail(*a): raise RuntimeError('private-upstream-token')
    monkeypatch.setattr(ps5.service.ps5_discovery, '_agent_request', fail)
    with pytest.raises(AppError) as error: apply(ps5)
    assert error.value.code == 'ps5_discovery_failed'
    assert 'private-upstream-token' not in str(error.value)
    assert not ps5.writes


def test_approved_owner_application_clears_only_captured_proposal(env):
    proposal = {'resolution': env.body.resolution}
    env.console['owner_pending'] = {'connection': proposal.copy(), 'other': {'keep': True}}
    apply(env, owner_user_id='owner', approved_proposal=proposal)
    assert env.writes[0]['version'] == 8
    assert any("owner_pending = owner_pending - 'connection'" in sql for sql in env.sql)


def test_ps4_proposal_does_not_apply_or_touch_new_schema(env):
    body = owner.ConnectionSettingsIn()
    result = env.service.validate_proposal(object(), CID, env.console, body, ACCOUNT, 'owner')
    assert result['network_route'] == 'internet_psn'
    assert 'ps5_option_id' not in result
    assert not env.writes and not env.sql


@pytest.mark.parametrize('platform', ['PS4', 'PS5'])
def test_owner_lan_proposal_is_gated_and_preserves_host(env, monkeypatch, platform):
    env.console['platform_code'] = platform
    body = owner.ConnectionSettingsIn(network_route='lan', internal_host='192.0.2.1', console_identifier='Sala')
    with pytest.raises(AppError):
        env.service.validate_proposal(object(), CID, env.console, body, None, 'owner')
    monkeypatch.setattr(env.service, 'get_settings', lambda conn: {'ps5_psn_enabled': True})
    result = env.service.validate_proposal(object(), CID, env.console, body, None, 'owner')
    assert result['internal_host'] == '192.0.2.1'
    assert 'ps5_selection_id' not in result
    assert not env.writes


def test_owner_lan_rejects_invalid_host_and_ps5_option(env, monkeypatch):
    monkeypatch.setattr(env.service, 'get_settings', lambda conn: {'ps5_psn_enabled': True})
    for values in ({'internal_host': 'bad/host'}, {'internal_host': '192.0.2.1', 'ps5_option_id': 'opaque'}):
        with pytest.raises(AppError):
            env.service.validate_proposal(object(), CID, env.console,
                owner.ConnectionSettingsIn(network_route='lan', console_identifier='Sala', **values), None, 'owner')


def test_owner_lan_requires_local_identifier(env, monkeypatch):
    monkeypatch.setattr(env.service, 'get_settings', lambda conn: {'ps5_psn_enabled': True})
    with pytest.raises(AppError):
        env.service.validate_proposal(object(), CID, env.console,
            owner.ConnectionSettingsIn(network_route='lan', internal_host='192.0.2.1'), None, 'owner')


def test_approved_owner_lan_does_not_require_internet_account(env):
    env.body.network_route = 'lan'
    env.body.internal_host = '192.0.2.1'
    env.body.console_identifier = 'Sala'
    env.body.psn_account_id = None
    pending = {'network_route': 'lan', 'internal_host': '192.0.2.1'}
    env.console['owner_pending'] = {'connection': pending}
    apply(env, owner_user_id='owner', approved_proposal=pending)
    assert env.writes[0]['network_route'] == 'lan'
    assert env.writes[0]['psn_account_id'] is None


@pytest.mark.parametrize('flag', [None, False, 'true', 1])
def test_owner_lan_flag_requires_literal_true(env, monkeypatch, flag):
    monkeypatch.setattr(env.service, 'get_settings', lambda conn: {'ps5_psn_enabled': flag})
    with pytest.raises(AppError):
        env.service.validate_proposal(object(), CID, env.console,
            owner.ConnectionSettingsIn(network_route='lan', internal_host='192.0.2.1'), None, 'owner')


def test_public_features_exposes_only_literal_ps5_flag(monkeypatch):
    from app.routers import catalog
    from app.services.settings_store import DEFAULTS
    @contextmanager
    def connection():
        yield object()
    monkeypatch.setattr(catalog, 'get_pool', lambda: SimpleNamespace(connection=connection))  # card 539: sem transação
    for flag in (True, False, None, 'true', 1):
        monkeypatch.setattr(catalog, 'get_settings', lambda conn: {**DEFAULTS, 'ps5_psn_enabled': flag})
        assert catalog._features()['ps5_psn_enabled'] is (flag is True)  # card 537: a rota agora envolve esta montagem em cache


def test_ps5_proposal_preserves_applied_selection(ps5, monkeypatch):
    # A proposta não pode invalidar a referência aplicada antes da aprovação.
    monkeypatch.setattr(ps5.service.ps5_selection, 'persist_selection',
                        lambda *a, **kw: pytest.fail('invalidaria configuração aplicada'))
    body = owner.ConnectionSettingsIn(ps5_option_id='fresh')
    with ps5.service.tx() as conn:
        result = ps5.service.validate_proposal(conn, CID, ps5.console, body, ACCOUNT, 'owner')
    assert result['ps5_selection_id'] == str(SELECTION)
    assert not ps5.writes


def test_ps5_proposal_version_is_checked_before_selection_write(ps5, monkeypatch):
    monkeypatch.setattr(ps5.service.ps5_selection, 'persist_selection',
                        lambda *a, **kw: pytest.fail('escrita antes da versão'))
    body = owner.ConnectionSettingsIn(ps5_option_id='fresh', expected_version=6)
    with ps5.service.tx() as conn, pytest.raises(AppError) as error:
        ps5.service.validate_proposal(conn, CID, ps5.console, body, ACCOUNT, 'owner')
    assert error.value.code == 'connection_version_conflict'


def test_database_concurrency_conflict_is_sanitized(env, monkeypatch):
    from psycopg.errors import SerializationFailure
    def fail(*args): raise SerializationFailure('private-database-detail')
    monkeypatch.setattr(env.service, 'update', fail)
    with pytest.raises(AppError) as error: apply(env)
    assert error.value.code == 'connection_conflict'
    assert 'private-database-detail' not in str(error.value)

@pytest.mark.parametrize('account_changed', [False, True])
def test_owner_diagnostics_rechecks_account_after_external_window(monkeypatch, account_changed):
    row = {'owner_approved_at': 'approved', 'owner_review_status': 'approved', 'agent_id': AGENT,
           'owner_pending': {}, 'platform_code': 'PS4'}
    cfg = {'method': 'remote_play_native', 'network_route': 'internet_psn', 'version': 7, 'psn_account_id': ACCOUNT}
    account = {'id': ACCOUNT, 'status': 'linked', 'agent_id': AGENT, 'credentials_enc': None}
    reads = []
    @contextmanager
    def tx(*a): yield object()
    def psn_for(*a, **kw):
        reads.append(True)
        return account | {'id': UUID(int=99) if account_changed and len(reads) > 1 else ACCOUNT}
    def one(conn, sql, args):
        if 'game_sessions' in sql: return None
        if 'console_connection_configs' in sql: return cfg
        if 'console_diagnostic_runs' in sql: return {'id': 'existing', 'status': 'running'}
        raise AssertionError(sql)
    monkeypatch.setattr(owner, 'tx', tx)
    monkeypatch.setattr(owner, 'owned_console', lambda *a, **kw: row)
    monkeypatch.setattr(owner, '_psn_for', psn_for)
    monkeypatch.setattr(owner, 'one', one)
    monkeypatch.setattr(owner.admin, 'one', one)
    if account_changed:
        with pytest.raises(AppError):
            owner.owner_run_diagnostics(CID, SimpleNamespace(user_id='owner'))
    else:
        assert owner.owner_run_diagnostics(CID, SimpleNamespace(user_id='owner'))['id'] == 'existing'

@pytest.mark.parametrize('source', ['option', 'proposal'])
def test_initial_ps5_apply_persists_after_account_update(ps5, monkeypatch, source):
    ps5.cfg['psn_account_id'] = None
    ps5.cfg['ps5_selection_id'] = None
    calls = []
    def persist(duid, cid, account_id, **kwargs):
        assert ps5.writes[0]['psn_account_id'] == ACCOUNT
        assert kwargs['destination'] == 'configuration'
        assert duid == 'ab' * 32
        assert ps5.depth == 1
        calls.append(cid)
        return {'selection_id': SELECTION, 'revision': 2}
    monkeypatch.setattr(ps5.service.ps5_selection, 'persist_resolved_selection', persist)
    if source == 'option':
        ps5.body.ps5_option_id, ps5.body.ps5_selection_id = 'original', None
        apply(ps5)
    else:
        proposal = {'ps5_selection_id': str(SELECTION)}
        ps5.console['owner_pending'] = {'connection': proposal.copy()}
        apply(ps5, owner_user_id='owner', approved_proposal=proposal)
    assert calls == [CID]

@pytest.mark.parametrize('error_type', ['IntegrityError', 'CheckViolation', 'ExclusionViolation'])
def test_existing_integrity_errors_reach_original_handler(env, monkeypatch, error_type):
    import psycopg
    from psycopg import errors
    cls = psycopg.IntegrityError if error_type == 'IntegrityError' else getattr(errors, error_type)
    original = cls('synthetic-business-rule')
    def fail(*args): raise original
    monkeypatch.setattr(env.service, 'update', fail)
    with pytest.raises(cls) as error: apply(env)
    assert error.value is original


def test_identical_approved_proposal_only_clears_pending(env):
    proposal = {'resolution': env.body.resolution}
    env.console['owner_pending'] = {'connection': proposal.copy(), 'other': {'keep': True}}
    result = apply(env, owner_user_id='owner', approved_proposal=proposal, only_if_changed=True)
    assert result['applied'] is False
    assert not env.writes
    assert env.cfg['version'] == 7
    assert any("owner_pending = owner_pending - 'connection'" in sql for sql in env.sql)
    assert not any('is_published=false' in sql for sql in env.sql)


def test_identical_ps5_revalidates_inventory_without_reapplication(ps5):
    ps5.cfg.update(resolution='720p', fps=30, codec='h264', bitrate_kbps=6000)
    result = apply(ps5, only_if_changed=True)
    assert result['applied'] is False
    assert ps5.calls == ['announcement', 'inventory']
    assert not ps5.writes

@pytest.mark.parametrize('change', ['version', 'proposal', 'account', 'approval'])
def test_identical_proposal_rechecks_context_before_clearing(env, monkeypatch, change):
    proposal = {'resolution': env.body.resolution}
    env.console['owner_pending'] = {'connection': proposal.copy()}
    original = env.service._prepare_ps5
    def prepare(*args):
        snapshot = original(*args)
        if change == 'version': env.cfg['version'] += 1
        elif change == 'proposal': env.console['owner_pending'] = {'connection': {'resolution': '720p'}}
        elif change == 'account': env.console['owner_requested_psn_account_id'] = UUID(int=99)
        else: env.console['owner_review_status'] = 'changes_pending'
        return snapshot
    monkeypatch.setattr(env.service, '_prepare_ps5', prepare)
    with pytest.raises(AppError):
        apply(env, owner_user_id='owner', approved_proposal=proposal, only_if_changed=True)
    assert not env.writes
    assert not any("owner_pending = owner_pending - 'connection'" in sql for sql in env.sql)


def test_identical_ps5_still_rejects_removed_device(ps5):
    ps5.cfg.update(resolution='720p', fps=30, codec='h264', bitrate_kbps=6000)
    ps5.inventory = []
    with pytest.raises(AppError) as error: apply(ps5, only_if_changed=True)
    assert error.value.code == 'ps5_selection_invalid'
    assert not ps5.writes


def test_legacy_raw_ps5_request_keeps_validation_error_contract(env):
    env.console['platform_code'] = 'PS5'
    env.body.psn_device_uid = 'ab' * 32
    with pytest.raises(AppError) as error: apply(env)
    assert error.value.status == 422
    assert error.value.code == 'validation_error'
    assert 'network_route' in error.value.extra['fields']
    assert not env.writes
    assert all('ps5_' not in sql for sql in env.sql)

@pytest.mark.parametrize('change', ['psn_account_id', 'agent_id', 'network_route'])
@pytest.mark.parametrize('status', ['confirmed', 'active'])
def test_card417_rejects_partial_ps5_context_change_with_paid_reservation(env, monkeypatch, change, status):
    env.console['platform_code'] = 'PS5'
    monkeypatch.setattr(env.service, 'require_ps5_psn', lambda *a: None)
    monkeypatch.setattr(env.service, 'future_paid', lambda conn, console_id=None: [{'status': status}])
    if change == 'network_route': env.cfg[change] = 'lan'
    else: env.cfg[change] = UUID(int=99)
    monkeypatch.setattr(env.service.agent_capacity, 'lock_agent', lambda *a: None)
    monkeypatch.setattr(env.service.agent_capacity, 'validate', lambda *a, **kw: None)
    with pytest.raises(AppError) as error:
        apply(env)
    assert error.value.code == 'ps5_selection_required_paid_reservation'
    assert 'reserva' in error.value.message.lower() and 'PS5' in error.value.message
    assert not env.writes

@pytest.mark.parametrize('change', ['psn_account_id', 'agent_id', 'network_route'])
@pytest.mark.parametrize('reservations', [[], [{'status': 'pending_payment'}]])
def test_card417_allows_partial_ps5_context_change_without_paid_reservation(env, monkeypatch, change, reservations):
    env.console['platform_code'] = 'PS5'
    monkeypatch.setattr(env.service, 'require_ps5_psn', lambda *a: None)
    monkeypatch.setattr(env.service, 'future_paid', lambda conn, console_id=None: reservations)
    if change == 'network_route': env.cfg[change] = 'lan'
    else: env.cfg[change] = UUID(int=99)
    monkeypatch.setattr(env.service.agent_capacity, 'lock_agent', lambda *a: None)
    monkeypatch.setattr(env.service.agent_capacity, 'validate', lambda *a, **kw: None)
    apply(env)
    assert env.writes[0]['ps5_selection_id'] is None


def test_card417_unchanged_partial_ps5_remains_allowed_with_paid_reservation(env, monkeypatch):
    env.console['platform_code'] = 'PS5'
    monkeypatch.setattr(env.service, 'require_ps5_psn', lambda *a: None)
    monkeypatch.setattr(env.service, 'future_paid', lambda conn, console_id=None: [{'status': 'confirmed'}])
    apply(env)
    assert env.writes[0]['ps5_selection_id'] is None

@pytest.mark.parametrize('paid', [False, True])
def test_card417_changing_from_psn_to_lan_is_guarded(env, monkeypatch, paid):
    env.console['platform_code'] = 'PS5'
    env.body.network_route = 'lan'
    env.body.internal_host = '192.0.2.10'
    env.body.console_identifier = 'PS5-QA'
    monkeypatch.setattr(env.service, 'future_paid', lambda conn, console_id=None: [{'status': 'confirmed'}] if paid else [])
    if paid:
        with pytest.raises(AppError) as error: apply(env)
        assert error.value.code == 'ps5_route_paid_reservation'
        assert 'resolva as reservas' in error.value.message.lower() and 'LAN' in error.value.message
        assert not env.writes
    else:
        apply(env)
        assert env.writes[0]['network_route'] == 'lan'


def test_card417_valid_ps5_selection_allows_change_with_paid_reservation(ps5, monkeypatch):
    ps5.cfg['psn_account_id'] = UUID(int=99)
    monkeypatch.setattr(ps5.service, 'future_paid', lambda *a, **kw: pytest.fail('verified selection must not be blocked'))
    monkeypatch.setattr(ps5.service.ps5_selection, 'persist_resolved_selection', lambda *a, **kw: None)
    apply(ps5)
    assert ps5.writes[0]['psn_account_id'] == ACCOUNT
    assert ps5.calls == ['announcement', 'inventory']


@pytest.mark.parametrize('method', ['unconfigured', 'simulated'])
def test_card417_method_change_keeps_affected_reservations_error(env, monkeypatch, method):
    from datetime import datetime, timezone
    env.console['platform_code'] = 'PS5'
    env.body.method = method
    env.body.network_route = 'lan'
    env.body.agent_id = None
    future = [{'status': 'confirmed', 'code': 'RES-417', 'starts_at': datetime(2099, 1, 1, tzinfo=timezone.utc)}]
    monkeypatch.setattr(env.service, 'future_paid', lambda conn, console_id=None: future)
    with pytest.raises(AppError) as error:
        apply(env)
    assert error.value.code == 'affected_reservations'
    assert error.value.extra['reservations'][0]['code'] == 'RES-417'
    assert not env.writes


def test_card417_lan_agent_change_with_paid_reservation_does_not_require_ps5_selection(env, monkeypatch):
    env.console['platform_code'] = 'PS5'
    env.cfg['network_route'] = env.body.network_route = 'lan'
    env.cfg['agent_id'] = UUID(int=99)
    env.body.internal_host = '192.0.2.10'
    env.body.console_identifier = 'PS5-QA'
    monkeypatch.setattr(env.service, 'future_paid', lambda conn, console_id=None: [{'status': 'confirmed'}])
    monkeypatch.setattr(env.service.agent_capacity, 'lock_agent', lambda *a: None)
    monkeypatch.setattr(env.service.agent_capacity, 'validate', lambda *a, **kw: None)
    apply(env)
    assert env.writes[0]['agent_id'] == AGENT
