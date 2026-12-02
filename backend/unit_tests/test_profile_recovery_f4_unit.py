"""A consulta e o novo preparo nunca usam uma prova antiga para reativar o agente."""
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from app.gamebridge import AdapterResult
from app.gamebridge.contract import ConsoleRef
from app.services import console_reconnect as reconnect


NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize('generation,allowed', [(7, False), (8, False), (9, True)])
def test_recovery_proof_must_exceed_persisted_floor(monkeypatch, generation, allowed):
    check = dict(status='confirmado', generation=generation, profile_version=2, at=NOW.isoformat())
    data = dict(session_id='', session_active=False, screen_state='confirmada',
                video_generation=generation, profile_check=check, streaming=True)
    adapter = Mock()
    adapter.get_stream_status.side_effect = lambda *a: AdapterResult(True, False, data=dict(data))
    adapter.prepare_console.return_value = AdapterResult(True, False, data={'profile_check': check})
    def start(*a):
        data.update(session_id='session', session_active=True)
        return AdapterResult(True, False)
    adapter.start_stream.side_effect = start
    ref = ConsoleRef('qa', 'PS4', 'remote_play_native', settings={'screen_guard_enabled': True,
        'profile_version': 2, 'profile_generation': 7, 'profile_proof_at': NOW-timedelta(minutes=1),
        'profile_recovery_game': {'recovery_session_id': 'session', 'profile_generation_floor': 8}})
    monkeypatch.setattr(reconnect, 'get_adapter', lambda *a: adapter)
    monkeypatch.setattr(reconnect.timeutil, 'now', lambda: NOW)
    result, _, _ = reconnect._fetch(ref, 'session', 'remote_play_native')
    assert adapter.start_stream.called is allowed
    if allowed:
        assert ref.settings['profile_generation'] == 9
        assert result['session_active'] is True
    else:
        assert result['streaming'] is False
        assert result['profile_check'] is None


def test_legacy_poll_never_prepares_or_rewrites_status(monkeypatch):
    adapter = Mock()
    data = {'session_id': '', 'session_active': False}
    adapter.get_stream_status.return_value = AdapterResult(True, False, data=data)
    monkeypatch.setattr(reconnect, 'get_adapter', lambda *a: adapter)
    ref = ConsoleRef('qa', 'PS4', 'remote_play_native', settings={})
    result, _, _ = reconnect._fetch(ref, 'session', 'remote_play_native')
    assert result == data
    adapter.prepare_console.assert_not_called()


def test_live_new_proof_after_api_restart_does_not_restart_preparation(monkeypatch):
    check = dict(status='confirmado', generation=9, profile_version=2, at=(NOW-timedelta(seconds=40)).isoformat())
    data = dict(session_id='session', session_active=True, screen_state='confirmada',
                video_generation=9, profile_check=check, streaming=True)
    adapter = Mock()
    adapter.get_stream_status.return_value = AdapterResult(True, False, data=data)
    adapter.prepare_console.side_effect = AssertionError('uma prova ativa nova não deve ser invalidada')
    ref = ConsoleRef('qa', 'PS4', 'remote_play_native', settings={'screen_guard_enabled': True,
        'profile_version': 2, 'profile_generation': 7, 'profile_recovery_min_generation': 8,
        'profile_recovery_game': {'recovery_session_id': 'session', 'profile_generation_floor': 9}})
    monkeypatch.setattr(reconnect, 'get_adapter', lambda *a: adapter)
    monkeypatch.setattr(reconnect.timeutil, 'now', lambda: NOW)
    result, _, _ = reconnect._fetch(ref, 'session', 'remote_play_native')
    assert result == data
    adapter.prepare_console.assert_not_called()
