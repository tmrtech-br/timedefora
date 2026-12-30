from types import SimpleNamespace
from dataclasses import replace
import threading
import time

import pytest

from consoleagent.config import AgentConfig
from consoleagent.links import GuestPad, LinkError
from consoleagent.runtime import ConsoleRuntime, Deps, Target, target_from
from test_mel0049_guest_pad import Controller


def test_runtime_routes_guest_without_touching_primary():
    controller = Controller()
    guest = SimpleNamespace(state='active', pad=GuestPad(controller))
    link = SimpleNamespace(running=True, _guest=guest, controls_robust_enabled=False)
    cfg = AgentConfig('https://example.invalid', 'fake-agent', 'fake-command')
    runtime = ConsoleRuntime(cfg, Deps(link=link))
    runtime._target = Target('console', 'internet_psn', None, 'PS5', 'ps5', 'ps5', player_count=2)
    runtime.session_id = 'session'
    runtime.input('session', {'seat': 1, 'type': 'button', 'name': 'cross', 'pressed': True})
    assert controller.events == [('button', 1, 'CROSS', True)]
    with pytest.raises(PermissionError):
        runtime.input('session', {'seat': 1, 'type': 'button', 'name': 'share', 'pressed': True})
    guest.state = 'lost'
    assert not runtime.streaming


def test_multiplayer_payload_is_rejected_with_default_config():
    cfg = AgentConfig('https://example.invalid', 'fake-agent', 'fake-command')
    body = {'target': {'platform_code': 'PS4', 'route': 'lan',
                       'multiplayer': {'player_count': 2, 'guest_account_id': '123'}}}
    with pytest.raises(ValueError):
        target_from(cfg, 'console', body)


def test_loss_fences_both_controls_and_records_outage(monkeypatch):
    controller = Controller()
    guest = SimpleNamespace(state='active', pad=GuestPad(controller))
    link = SimpleNamespace(running=True, _guest=guest, controls_robust_enabled=False)
    cfg = AgentConfig('https://example.invalid', 'fake-agent', 'fake-command')
    runtime = ConsoleRuntime(cfg, Deps(link=link))
    runtime._target = Target('console', 'internet_psn', None, 'PS5', 'ps5', 'ps5', player_count=2)
    runtime.session_id = 'session'
    resets = []
    runtime.pad = SimpleNamespace(reset_strict=lambda: resets.append('strict'), reset=lambda: None, close=lambda: None)
    monkeypatch.setattr(runtime, '_job_event', lambda *args, **kwargs: None)
    runtime._guest_loss('seat_lost', 10.0, False)
    assert not runtime.streaming and resets == ['strict']
    assert runtime._guest_lost_since == 10.0 and runtime._input_connection is None
    monkeypatch.setattr(runtime, 'media_ready', lambda: False)
    assert runtime.stream_status()['outages'][-1]['sequence'] == runtime._outage_sequence
    assert runtime._down_since == 10.0
    with pytest.raises(LinkError):
        runtime.input('session', {'seat': 1, 'type': 'button', 'name': 'cross', 'pressed': True})
    assert controller.events == []


def test_guest_drop_timestamp_replaces_earlier_video_sample(monkeypatch):
    cfg = AgentConfig('https://example.invalid', 'fake-agent', 'fake-command')
    runtime = ConsoleRuntime(cfg, Deps(link=SimpleNamespace(running=True)))
    runtime._target = Target('console', 'internet_psn', None, 'PS5', 'ps5', 'ps5', player_count=2)
    runtime._down_since = 10.0
    runtime._outages = [{'sequence': 1, 'start': 10.0, 'end': None}]
    monkeypatch.setattr(runtime, '_job_event', lambda *args, **kwargs: None)
    runtime._guest_loss('seat_lost', 12.0, False)
    assert runtime._down_since == 12.0 and runtime._outages[-1]['start'] == 12.0


def test_failed_primary_neutralization_keeps_pad_for_cleanup():
    cfg = AgentConfig('https://example.invalid', 'fake-agent', 'fake-command')
    runtime = ConsoleRuntime(cfg, Deps(link=SimpleNamespace(running=True)))
    runtime._target = Target('console', 'internet_psn', None, 'PS5', 'ps5', 'ps5', player_count=2)
    def fail():
        raise LinkError('uncertain')
    pad = SimpleNamespace(reset_strict=fail, reset=lambda: pytest.fail('não apagar o estado'),
                          close=lambda: pytest.fail('não descartar o controle'))
    runtime.pad = pad
    runtime._drop_pad()
    assert runtime.pad is pad


def test_recovery_after_confirmed_cleanup_restores_only_same_session(monkeypatch):
    completed = threading.Event()
    link = SimpleNamespace(running=True, _guest=SimpleNamespace(state='lost'), controls_robust_enabled=False)
    def recover(primary, guest, callback):
        assert primary == b'primary!' and guest == b'guest-id'
        link._guest.state = 'active'
        completed.set()
    link.recover_guest = recover
    cfg = AgentConfig('https://example.invalid', 'fake-agent', 'fake-command')
    runtime = ConsoleRuntime(cfg, Deps(link=link))
    runtime._target = Target('console', 'internet_psn', None, 'PS5', 'ps5', 'ps5', player_count=2,
                             primary_account_bytes=b'primary!', guest_account_bytes=b'guest-id')
    runtime.session_id = 'session'
    monkeypatch.setattr(runtime, '_job_event', lambda *args, **kwargs: None)
    runtime._guest_loss('input_failure', time.monotonic(), True)
    assert completed.wait(3)
    runtime._guest_recovery_thread.join(3)
    assert runtime._guest_lost_since is None and runtime.streaming


def test_recovery_finishing_after_session_revocation_closes_link(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    link = SimpleNamespace(running=True, _guest=SimpleNamespace(state='lost'), controls_robust_enabled=False)
    def recover(*args):
        entered.set()
        assert release.wait(3)
        link._guest.state = 'active'
    stopped = []
    link.recover_guest, link.stop = recover, lambda: stopped.append(True)
    cfg = AgentConfig('https://example.invalid', 'fake-agent', 'fake-command')
    runtime = ConsoleRuntime(cfg, Deps(link=link))
    runtime._target = Target('console', 'internet_psn', None, 'PS5', 'ps5', 'ps5', player_count=2,
                             primary_account_bytes=b'primary!', guest_account_bytes=b'guest-id')
    runtime.session_id = 'session'
    monkeypatch.setattr(runtime, '_job_event', lambda *args, **kwargs: None)
    runtime._guest_loss('input_failure', time.monotonic(), True)
    assert entered.wait(3)
    with runtime._lock:
        runtime.session_id = None
    release.set()
    runtime._guest_recovery_thread.join(3)
    assert stopped == [True] and runtime._guest_lost_since is not None


def test_stream_start_preserves_prepared_multiplayer_identity(monkeypatch):
    cfg = AgentConfig('https://example.invalid', 'fake-agent', 'fake-command')
    runtime = ConsoleRuntime(cfg, Deps(link=SimpleNamespace(running=True)))
    runtime._target = Target('console', 'internet_psn', None, 'PS5', 'ps5', 'ps5', player_count=2,
                             primary_account_bytes=b'primary!', guest_account_bytes=b'guest-id')
    plain = replace(runtime._target, player_count=1, primary_account_bytes=b'', guest_account_bytes=b'')
    monkeypatch.setattr(runtime, 'start_session', lambda *args, **kwargs: (True, 'ok'))
    assert runtime._start_stream(plain, 'session') == (True, 'ok')
    changed = replace(plain, psn_account_id='other')
    assert runtime._start_stream(changed, 'session')[0] is False
