"""Contrato F3B: sem console real, segredos ou banco."""
from datetime import datetime, timedelta, timezone

import httpx
from app.core import endpoint_http
import pytest

from app.gamebridge.agent_client import DirectRemotePlayAdapter
from app.gamebridge.contract import AdapterError, ConsoleRef
from app.services import profile_guard


NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)


def proof(**overrides):
    return {**dict(status='confirmado', generation=7, profile_version=2, at=NOW.isoformat()), **overrides}


@pytest.mark.parametrize('status', ['divergente', 'inconclusivo', None])
def test_only_confirmed_proof(status):
    check = {**proof(), 'status': status}
    assert not profile_guard.valid_proof(check, 2, 7, NOW)


def test_version_generation_and_freshness():
    assert profile_guard.valid_proof(proof(), 2, 7, NOW)
    for change in ({'generation': 6}, {'generation': True}, {'profile_version': 1},
                   {'at': 'invalid'}, {'at': NOW.replace(tzinfo=None).isoformat()},
                   {'at': (NOW + timedelta(seconds=1)).isoformat()}):
        assert not profile_guard.valid_proof({**proof(), **change}, 2, 7, NOW)
    assert not profile_guard.valid_proof(proof(), 2, 7, NOW + timedelta(seconds=31))
    assert not profile_guard.valid_proof(proof(generation=2**64), 2, 2**64, NOW)


@pytest.mark.parametrize('state', ['proposto', 'suspenso', 'retirado', None])
def test_unapproved_profile_has_empty_target(state):
    row = dict(state=state, version=2, profile_version=2, is_current=True,
               approved_at=NOW, approved_by='qa', display_name='Nome exato')
    assert profile_guard.profile_target(row) == dict(expected_profile_name='', profile_version=None,
                                                    profile_name_unique=False)


def test_approved_profile_preserves_exact_name_and_rejects_stale_version():
    row = dict(state='aprovado_para_teste', version=2, profile_version=2, is_current=True,
               approved_at=NOW, approved_by='qa', display_name='Nome exato',
               name_unique_attested_by='qa', name_unique_attested_at=NOW, name_unique_attested_version=2)
    assert profile_guard.profile_target(row)['expected_profile_name'] == 'Nome exato'
    assert profile_guard.profile_target(row)['profile_name_unique'] is True
    assert profile_guard.profile_target({**row, 'profile_version': 3})['profile_name_unique'] is False
    assert profile_guard.profile_target({**row, 'profile_expired_at': NOW})['profile_name_unique'] is False


@pytest.mark.parametrize('evidence', [dict(), dict(name_unique_attested_by='qa'),
    dict(name_unique_attested_by='qa', name_unique_attested_at=NOW, name_unique_attested_version=1),
    dict(name_unique_attested_by=None, name_unique_attested_at=NOW, name_unique_attested_version=2),
    dict(name_unique_attested_by='qa', name_unique_attested_at=None, name_unique_attested_version=2)])
def test_generic_approval_never_attests_name_exclusivity(evidence):
    row = dict(state='aprovado_para_teste', version=2, profile_version=2, is_current=True,
               approved_at=NOW, approved_by='qa', display_name='Nome exato', **evidence)
    assert profile_guard.profile_target(row)['profile_name_unique'] is False


def ref(enabled=True):
    return ConsoleRef('qa', 'PS4', 'remote_play_direct', agent_endpoint='https://agent.invalid',
                      agent_token='synthetic', settings={'screen_guard_enabled': enabled,
                      'expected_profile_name': 'Nome exato', 'profile_version': 2, 'profile_name_unique': True})


@pytest.mark.parametrize('capabilities', [[], ['strict_pairing_v1'], ['screen_guard']])
def test_pairing_alone_is_not_screen_support(monkeypatch, capabilities):
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **k: httpx.Response(200, json={'capabilities': capabilities}))
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **k: pytest.fail('agente incompatível recebeu comando'))
    with pytest.raises(AdapterError):
        DirectRemotePlayAdapter().prepare_console(ref(), {})


def test_supported_agent_receives_profile_contract(monkeypatch):
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **k: httpx.Response(200, json={
        'capabilities': ['strict_pairing_v1', 'screen_guard']}))
    sent = []
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **k: sent.append(k['json']) or httpx.Response(200, json={'ok': True}))
    DirectRemotePlayAdapter().prepare_console(ref(), {'title_id': 'QA'})
    assert sent[0]['target']['expected_profile_name'] == 'Nome exato'
    assert sent[0]['target']['profile_version'] == 2
    assert sent[0]['target']['profile_name_unique'] is True


def test_disabled_retains_legacy_target_and_no_probe(monkeypatch):
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **k: pytest.fail('sondagem no modo legado'))
    sent = []
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **k: sent.append(k['json']) or httpx.Response(200, json={'ok': True}))
    DirectRemotePlayAdapter().prepare_console(ref(False), {})
    assert 'expected_profile_name' not in sent[0]['target']


@pytest.mark.parametrize('change', [
    {'video_generation': 6}, {'video_generation': 8}, {'profile_check': None},
    {'profile_check': proof(status='inconclusivo')},
    {'session_id': '', 'session_active': False, 'video_generation': 8},
    {'screen_state': 'interrompida'}, {'session_id': 'another'}, {'session_active': False},
    {'profile_check': {**proof(), 'at': (NOW - timedelta(seconds=1)).isoformat()}},
])
def test_live_proof_rejects_other_session_generation_or_restart(monkeypatch, change):
    monkeypatch.setattr(profile_guard.timeutil, 'now', lambda: NOW)
    from app.gamebridge import AdapterResult
    adapter = type('Agent', (), {'get_stream_status': lambda *a: AdapterResult(True, False, data={
        'session_id': 'session', 'session_active': True, 'video_generation': 7,
        'screen_state': 'confirmada', 'profile_check': proof(), **change})})()
    target = ref()
    target.settings.update(profile_generation=7, profile_proof_at=NOW)
    with pytest.raises(AdapterError):
        profile_guard.require_live(adapter, target, 'session')


def test_live_session_can_rejoin_after_initial_thirty_seconds(monkeypatch):
    from app.gamebridge import AdapterResult
    from unittest.mock import Mock
    monkeypatch.setattr(profile_guard.timeutil, 'now', lambda: NOW + timedelta(minutes=5))
    target = ref()
    target.settings.update(profile_generation=7, profile_proof_at=NOW)
    agent = Mock()
    agent.get_stream_status.return_value = AdapterResult(True, False, data={'session_id': 'session',
        'session_active': True, 'video_generation': 7, 'screen_state': 'confirmada', 'profile_check': proof()})
    profile_guard.require_live(agent, target, 'session', starting=True)


def test_preparation_cannot_reuse_proof_from_previous_generation(monkeypatch):
    from app.gamebridge import AdapterResult
    from unittest.mock import Mock
    monkeypatch.setattr(profile_guard.timeutil, 'now', lambda: NOW)
    agent = Mock()
    agent.get_stream_status.return_value = AdapterResult(True, False, data={
        'video_generation': 8, 'screen_state': 'confirmada', 'profile_check': proof()})
    with pytest.raises(AdapterError):
        profile_guard.require_prepared(agent, ref(), AdapterResult(True, False, data={'profile_check': proof()}))


def test_input_sends_pinned_generation(monkeypatch):
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **k: httpx.Response(200, json={
        'capabilities': ['strict_pairing_v1', 'screen_guard']}))
    sent = []
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **k: sent.append(k['json']) or httpx.Response(200, json={'ok': True}))
    target = ref()
    target.settings['profile_generation'] = 7
    DirectRemotePlayAdapter().send_input(target, 'session', {'type': 'button', 'name': 'cross'})
    assert sent[0]['generation'] == 7


@pytest.mark.parametrize('guarded', [True, False])
def test_discarded_protected_preparation_does_not_sleep_another_profile(monkeypatch, guarded):
    from contextlib import contextmanager
    from unittest.mock import Mock
    from app.services import preparation
    from app.gamebridge import AdapterResult
    @contextmanager
    def transaction():
        yield Mock()
    adapter = Mock()
    adapter.prepare_console.return_value = AdapterResult(True, False)
    monkeypatch.setattr(preparation, 'tx', transaction)
    monkeypatch.setattr(preparation, '_claim', lambda *a: (
        {'console_id': 'qa'}, adapter, ref(guarded), {}, ('preparation', 1)))
    monkeypatch.setattr(preparation.profile_guard, 'require_prepared', lambda *a: None)
    monkeypatch.setattr(preparation, '_persist_attempt', lambda *a: 'discarded')
    stop = Mock()
    monkeypatch.setattr(preparation.console_power, 'standby_after_cancel', stop)
    assert preparation.ensure_now('reservation') == 'failed'
    assert stop.called is (not guarded)
