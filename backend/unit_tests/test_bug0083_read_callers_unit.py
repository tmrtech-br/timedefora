from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import Mock

import httpx
from app.core import endpoint_http
import pytest

from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
from app.gamebridge.contract import AdapterError, AdapterResult, ConsoleRef
from app.routers import launch_scripts
from app.services import console_reconnect, operational_leases, profile_guard


@pytest.fixture
def unavailable(monkeypatch):
    ref = ConsoleRef('qa', 'PS5', 'remote_play_native', agent_endpoint='https://agent.invalid',
        agent_token='synthetic', settings={'network_route': 'internet_psn',
        'central_exclusion_enabled': True, 'screen_guard_enabled': True})
    adapter = NativePsnOrLanRemotePlayAdapter()
    monkeypatch.setattr(operational_leases, 'for_dispatch', lambda *a: None)
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: pytest.fail('read without ownership must not dispatch'))
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: pytest.fail('read without ownership must not dispatch'))
    return adapter, ref


@pytest.mark.parametrize('starting', [False, True])
def test_require_live_propagates_unavailability_without_authorizing(unavailable, starting):
    adapter, ref = unavailable
    with pytest.raises(AdapterError) as error:
        profile_guard.require_live(adapter, ref, 'session', starting=starting)
    assert error.value.code == 'operation_lease_required'


def test_require_prepared_does_not_confirm_unavailable_status(unavailable):
    adapter, ref = unavailable
    with pytest.raises(AdapterError) as error:
        profile_guard.require_prepared(adapter, ref, AdapterResult(True, False))
    assert error.value.code == 'operation_lease_required'


@pytest.mark.parametrize('guard', [False, True])
def test_reconnect_fetch_has_no_observation_and_does_not_prepare(unavailable, monkeypatch, guard):
    adapter, ref = unavailable
    ref.settings['screen_guard_enabled'] = guard
    ref.settings['profile_recovery_game'] = {'profile_generation_floor': 8}
    prepare = Mock()
    monkeypatch.setattr(adapter, 'prepare_console', prepare)
    monkeypatch.setattr(console_reconnect, 'get_adapter', lambda *a: adapter)
    data, _, _ = console_reconnect._fetch(ref, 'session', adapter.method)
    assert data is None
    prepare.assert_not_called()


@pytest.fixture
def script_reader(unavailable, monkeypatch):
    adapter, ref = unavailable
    @contextmanager
    def transaction():
        yield Mock()
    monkeypatch.setattr(launch_scripts, 'tx', transaction)
    monkeypatch.setattr(launch_scripts, 'console_ref', lambda *a: ref)
    monkeypatch.setattr(launch_scripts, 'get_adapter', lambda *a: adapter)
    monkeypatch.setattr(launch_scripts, '_console', lambda *a: None)
    return ref


def test_script_evidence_has_no_screenshot_when_unavailable(script_reader):
    assert launch_scripts._evidence('qa', 'PPSA00001') is None


def test_script_status_returns_conflict_instead_of_idle_job(script_reader):
    from app.core.errors import AppError
    with pytest.raises(AppError) as error:
        launch_scripts._status('qa', None)
    assert error.value.status == 409
    assert error.value.code == 'operation_lease_required'


def test_reconnect_latest_unavailable_does_not_replace_observation_with_idle(monkeypatch):
    from app.services import ps5_psn
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    proof = {'status': 'confirmado', 'generation': 9, 'profile_version': 2, 'at': now.isoformat()}
    initial = {'session_id': 'session', 'session_active': True, 'screen_state': 'inconclusiva',
        'profile_check': None, 'streaming': False}
    checked = {'video_generation': 9, 'screen_state': 'confirmada', 'profile_check': proof}
    ref = ConsoleRef('qa', 'PS5', 'remote_play_native', agent_endpoint='https://agent.invalid',
        agent_token='synthetic', settings={'network_route': 'internet_psn', 'central_exclusion_enabled': True,
        'screen_guard_enabled': True, 'profile_version': 2, 'profile_generation': 7,
        'profile_recovery_game': {'profile_generation_floor': 8}})
    adapter = NativePsnOrLanRemotePlayAdapter()
    grant = {'generation': 1, 'binding': 'opaque'}
    monkeypatch.setattr(operational_leases, 'for_dispatch', Mock(side_effect=[grant, grant, None]))
    monkeypatch.setattr(ps5_psn, 'association_for_dispatch', lambda *a: {'contract': 'ps5_psn_v1'})
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: httpx.Response(200, json={
        'capabilities': ['strict_pairing_v1', 'screen_guard', 'ps5_psn_v1', operational_leases.CAPABILITY]}))
    post = Mock(side_effect=[httpx.Response(200, json={'ok': True, 'data': initial}),
        httpx.Response(200, json={'ok': True, 'data': checked})])
    monkeypatch.setattr(endpoint_http, 'post', post)
    monkeypatch.setattr(adapter, 'prepare_console', lambda *a: AdapterResult(True, False, data={'profile_check': proof}))
    monkeypatch.setattr(adapter, 'start_stream', lambda *a: AdapterResult(True, False))
    monkeypatch.setattr(console_reconnect, 'get_adapter', lambda *a: adapter)
    monkeypatch.setattr(console_reconnect.timeutil, 'now', lambda: now)
    data, _, _ = console_reconnect._fetch(ref, 'session', adapter.method)
    assert data == initial
    assert post.call_count == 2
