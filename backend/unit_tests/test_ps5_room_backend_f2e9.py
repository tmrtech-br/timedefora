"""Sala e reversão: somente banco e transporte simulados."""
from contextlib import contextmanager
from types import SimpleNamespace as NS

import pytest

from app.core.errors import AppError
from app.gamebridge.contract import AdapterError
from app.services import ps5_psn, sessions
from app.services import operational_leases
from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
import httpx
from app.core import endpoint_http
from test_ps5_adapter_association import private_selection


@pytest.mark.parametrize('enabled,generation,expected', [(False, None, False),
    (True, None, True), (False, 7, True), (False, True, False)])
def test_lan_lifecycle_is_opt_in_and_survives_drain(private_selection, enabled, generation, expected):
    ref, _ = private_selection
    ref.settings.update(network_route='lan', central_exclusion_enabled=enabled,
                        central_exclusion_generation=generation)
    assert NativePsnOrLanRemotePlayAdapter._target(ref)['ps5_lifecycle_enabled'] is expected


def test_real_adapter_drains_after_flag_disabled(monkeypatch, private_selection):
    ref, row = private_selection
    ref.settings.update(central_exclusion_enabled=False, central_exclusion_generation=7)
    monkeypatch.setattr(ps5_psn, 'get_settings', lambda c: {})
    monkeypatch.setattr(ps5_psn, 'one', lambda conn, sql, args: {'id': 'admitted'} if 'from game_sessions' in sql else row)
    monkeypatch.setattr(operational_leases, 'for_dispatch', lambda *a: {'generation': 7})
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: NS(status_code=200,
        json=lambda: {'capabilities': ['ps5_psn_v1', operational_leases.CAPABILITY]}))
    sent = []
    def post(*a, **kw):
        sent.append(kw['json'])
        return NS(status_code=200, json=lambda: {'ok': True})
    monkeypatch.setattr(endpoint_http, 'post', post)
    result = NativePsnOrLanRemotePlayAdapter()._call(ref, 'stream/webrtc', {'session_id': 'admitted'})
    assert result['ok'] and sent[0]['operational_lease']['generation'] == 7


@pytest.mark.parametrize('action', ['stream/start', 'stream/webrtc', 'stream/status', 'input', 'metrics'])
def test_disabled_allows_only_admitted_live_session(monkeypatch, private_selection, action):
    ref, row = private_selection
    ref.settings['central_exclusion_generation'] = 7
    monkeypatch.setattr(ps5_psn, 'get_settings', lambda c: {'ps5_psn_enabled': False})
    reads = []
    def one(conn, sql, args):
        reads.append(sql)
        return {'id': 'admitted'} if 'from game_sessions' in sql else row
    monkeypatch.setattr(ps5_psn, 'one', one)
    result = ps5_psn.association_for_dispatch(ref, {'capabilities': ['ps5_psn_v1']},
                                           {'action': action, 'session_id': 'admitted'})
    assert result['selection_id'] == 'selection'
    assert any('operational_leases' in sql and 'contract_ends_at' in sql for sql in reads)


@pytest.mark.parametrize('operation', [None, {}, {'action': 'connect', 'session_id': 's'},
    {'action': 'console/prepare', 'session_id': 's'}, {'action': 'stream/start', 'session_id': ''}])
def test_disabled_does_not_admit_new_work(monkeypatch, private_selection, operation):
    ref, _ = private_selection
    monkeypatch.setattr(ps5_psn, 'get_settings', lambda c: {})
    with pytest.raises(AppError) as error:
        ps5_psn.association_for_dispatch(ref, {'capabilities': ['ps5_psn_v1']}, operation)
    assert error.value.code == 'ps5_psn_disabled'


def test_disabled_rejects_expired_ended_or_unleased_session(monkeypatch, private_selection):
    ref, _ = private_selection
    ref.settings['central_exclusion_generation'] = 7
    monkeypatch.setattr(ps5_psn, 'get_settings', lambda c: {})
    monkeypatch.setattr(ps5_psn, 'one', lambda *a: None)
    with pytest.raises(AppError) as error:
        ps5_psn.association_for_dispatch(ref, {'capabilities': ['ps5_psn_v1']},
                                       {'action': 'stream/webrtc', 'session_id': 'ended'})
    assert error.value.code == 'ps5_psn_disabled'


@pytest.mark.parametrize('code', ['not_implemented', 'not_configured', 'invalid_session', 'agent_unreachable'])
@pytest.mark.parametrize('platform,method,enabled,generation,requires_confirmation', [
    ('PS4', 'remote_play_native', False, None, False),
    ('PS4', 'remote_play_native', True, None, False),
    ('PS5', 'remote_play_native', False, None, False),
    ('PS5', 'remote_play_native', True, None, True),
    ('PS5', 'remote_play_native', False, 7, True),
    ('PS4', 'unconfigured', False, None, False),
    ('PS5', 'unconfigured', False, None, False),
    ('PS5', 'unconfigured', False, 7, True),
])
def test_cleanup_error_preserves_legacy_unless_confirmation_required(
        monkeypatch, code, platform, method, enabled, generation, requires_confirmation):
    session = dict(id='s', console_id='c', reservation_id='r', agent_cleanup_attempt_until='attempt')
    finished = []
    class Connection:
        def execute(self, sql, args=()):
            row = session if sql.startswith('select console_id') or 'returning *' in sql else None
            if 'set agent_cleanup_pending=false' in sql:
                finished.append(True)
            return NS(fetchone=lambda: row)
    @contextmanager
    def tx():
        yield Connection()
    def stop(*a, **kw):
        raise AdapterError(code, 'falha simulada')
    monkeypatch.setattr(sessions, 'tx', tx)
    ref = NS(platform_code=platform, method=method, settings={
        'central_exclusion_enabled': enabled, 'central_exclusion_generation': generation})
    monkeypatch.setattr(sessions, 'console_ref', lambda *a: ref)
    monkeypatch.setattr(sessions, 'get_adapter', lambda *a: NS(revoke_input=lambda *a: None, stop_stream=stop))
    monkeypatch.setattr(sessions.agent_audit, 'record', lambda *a, **kw: None)
    monkeypatch.setattr(sessions.console_power, '_busy', lambda *a: False)
    monkeypatch.setattr(sessions, 'should_standby', lambda *a: False)
    sessions._cleanup_agent('s')
    expected_finished = not requires_confirmation and (
        method == 'unconfigured' or code in ('not_implemented', 'not_configured', 'invalid_session'))
    assert bool(finished) is expected_finished
