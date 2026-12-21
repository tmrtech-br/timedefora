from consoleagent.ps5_recovery import verify_recovery


def test_game_after_reconnect_unlocks():
    decisions = iter([('game', 'high'), ('game', 'high')])
    calls = []
    result = verify_recovery('before', lambda: 'after', lambda _: next(decisions),
                             lambda: calls.append('open'), lambda: True, lambda: True)
    assert result == 'confirmed' and calls == []


def test_two_other_reads_required_and_game_confirmed_after_reopen():
    decisions = iter([('game', 'high'), ('other', 'high'), ('other', 'high'), ('game', 'high')])
    calls = []
    result = verify_recovery('before', lambda: 'frame', lambda _: next(decisions),
                             lambda: calls.append('open') or True, lambda: True, lambda: True)
    assert result == 'confirmed' and calls == ['open']


def test_uncertainty_or_provider_failure_does_not_reopen():
    for decision in [('other', 'low'), ('uncertain', 'low'), None]:
        calls = []
        readings = iter([('game', 'high'), ('other', 'high'), decision])
        result = verify_recovery('before', lambda: 'frame', lambda _: next(readings),
                                 lambda: calls.append('open'), lambda: True, lambda: True)
        assert result == 'failed' and not calls


def test_failed_confirmation_is_inconclusive():
    decisions = iter([('game', 'high'), ('other', 'high'), ('other', 'high'), ('other', 'high')])
    result = verify_recovery('before', lambda: 'frame', lambda _: next(decisions),
                             lambda: True, lambda: True, lambda: True)
    assert result == 'failed'


def test_lost_session_or_failed_reconnection_fails_closed():
    calls = []
    result = verify_recovery('before', lambda: 'frame', lambda _: ('game', 'high'),
                             lambda: calls.append('open'), lambda: False, lambda: True)
    assert result == 'failed' and not calls


def test_runtime_blocks_player_input_while_checking(monkeypatch):
    from test_job_isolation import runtime
    rt, link = runtime(monkeypatch)
    rt.session_id = 's'
    link._on = True
    rt.job = None
    rt._screen_recovery = {'state': 'checking'}
    monkeypatch.setattr(rt, 'ensure_pad', lambda: (_ for _ in ()).throw(AssertionError('input reached pad')))
    rt.input('s', {'type': 'button', 'name': 'cross', 'pressed': True})


def test_memory_frame_does_not_enable_disk_collection(tmp_path):
    from PIL import Image
    from types import SimpleNamespace
    from consoleagent.ps5_disconnect import DisconnectObserver
    observer = DisconnectObserver(True, False, root=tmp_path, memory_frames=True)
    image = Image.new('RGB', (8, 8), 'blue')
    observer.observe(True, lambda: SimpleNamespace(ok=True, image=image))
    assert observer.observe(False, lambda: None) == 'disconnected'
    assert observer.take_event_frame() is image
    assert observer.take_event_frame() is None
    assert list(tmp_path.iterdir()) == []


def test_runtime_worker_reopens_only_after_two_readings_and_confirms(monkeypatch):
    import threading
    from types import SimpleNamespace
    from PIL import Image
    from consoleagent.runtime import ConsoleRuntime
    from consoleagent import ps5_recovery
    class Link:
        running = True
        counter = 0
        @property
        def last_video_at(self):
            self.counter += 1
            return self.counter
        def frame(self):
            return SimpleNamespace(ok=True, image=Image.new('RGB', (8, 8), 'blue'))
    rt = ConsoleRuntime.__new__(ConsoleRuntime)
    rt._lock = threading.RLock()
    rt.d = SimpleNamespace(link=Link())
    rt.cfg = SimpleNamespace()
    rt.session_id, rt._retired_sessions = 's', {}
    guard = {'session': 's', 'sequence': 10, 'state': 'checking', 'stop': threading.Event(),
             'connected': threading.Event(), 'target': object(), 'title': 'PPSA00001'}
    guard['connected'].set()
    monkeypatch.setattr(guard['stop'], 'wait', lambda seconds: False)
    rt._screen_recovery = guard
    rt._job_event = lambda *a, **kw: None
    readings = iter([('game', 'high'), ('other', 'high'), ('other', 'high'), ('game', 'high')])
    monkeypatch.setattr(ps5_recovery, 'classify_frame', lambda *a: next(readings))
    calls = []
    rt._reopen_ps5_on_request = lambda *a, **kw: calls.append(1) or True
    rt._run_screen_recovery(guard, Image.new('RGB', (8, 8), 'red'))
    assert guard['state'] == 'confirmed' and calls == [1]


def test_runtime_worker_ai_error_fails_closed(monkeypatch):
    import threading
    from types import SimpleNamespace
    from PIL import Image
    from consoleagent.runtime import ConsoleRuntime
    from consoleagent import ps5_recovery
    rt = ConsoleRuntime.__new__(ConsoleRuntime)
    rt._lock, rt.cfg, rt.session_id, rt._retired_sessions = threading.RLock(), SimpleNamespace(), 's', {}
    rt.d = SimpleNamespace(link=SimpleNamespace(running=True))
    guard = {'session': 's', 'sequence': 10, 'state': 'checking', 'stop': threading.Event(),
             'connected': threading.Event(), 'target': object(), 'title': 'PPSA00001'}
    rt._screen_recovery = guard
    rt._job_event = lambda *a, **kw: None
    monkeypatch.setattr(ps5_recovery, 'classify_frame', lambda *a: None)
    rt._reopen_ps5_on_request = lambda *a, **kw: (_ for _ in ()).throw(AssertionError('reopened'))
    rt._run_screen_recovery(guard, Image.new('RGB', (8, 8), 'red'))
    assert guard['state'] == 'released'


def test_disconnect_blocks_before_worker_and_does_not_call_ai_in_monitor(monkeypatch, tmp_path):
    import threading
    from types import SimpleNamespace
    from PIL import Image
    from consoleagent.ps5_disconnect import DisconnectObserver
    from test_job_isolation import runtime
    rt, link = runtime(monkeypatch)
    rt.cfg.ps5_recovery_ai_enabled = True
    rt.session_id = 's'
    rt._outage_sequence = 7
    rt._exit_target, rt._exit_title_id = object(), 'PPSA00001'
    observer = DisconnectObserver(True, False, root=tmp_path, memory_frames=True)
    rt._disconnect_observer = observer
    image = Image.new('RGB', (8, 8), 'blue')
    monkeypatch.setattr(link, 'frame', lambda: SimpleNamespace(ok=True, image=image))
    state = {'streaming': True}
    monkeypatch.setattr(rt, 'stream_status', lambda: state)
    monkeypatch.setattr(rt, '_drop_pad', lambda: None)
    monkeypatch.setattr(rt, '_job_event', lambda *a, **kw: None)
    launched = []
    monkeypatch.setattr(threading.Thread, 'start', lambda self: launched.append(self.name))
    rt._poll_ps5_disconnect('s')
    state['streaming'] = False
    rt._poll_ps5_disconnect('s')
    assert rt._screen_recovery['state'] == 'checking'
    assert rt._screen_recovery['sequence'] == 7
    assert 'ps5-screen-recovery' in launched
    state['streaming'] = True
    rt._poll_ps5_disconnect('s')
    assert rt._screen_recovery['connected'].is_set()
    observer.close()


def test_client_retries_only_unrecorded_event_and_never_quota_error():
    from types import SimpleNamespace
    from PIL import Image
    from consoleagent.ps5_recovery import classify_frame
    cfg = SimpleNamespace(api_url='https://api.invalid', agent_token='token')
    calls, delays = [], []
    def request(url, **kwargs):
        calls.append((url, kwargs))
        if len(calls) == 1:
            return SimpleNamespace(status_code=403)
        return SimpleNamespace(status_code=200, json=lambda: {'screen': 'game', 'confidence': 'high'})
    result = classify_frame(cfg, 's', 42, Image.new('RGB', (800, 450), 'blue'),
                            lambda: True, request=request, sleep=delays.append)
    assert result == ('game', 'high') and len(calls) == 2 and delays == [2]
    assert calls[0][1]['json']['agent_sequence'] == 42
    assert calls[0][1]['headers']['Authorization'] == 'Bearer token'
    calls.clear()
    def exhausted(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(status_code=429)
    assert classify_frame(cfg, 's', 42, Image.new('RGB', (8, 8)),
                          lambda: True, request=exhausted, sleep=delays.append) is None
    assert len(calls) == 1


def test_recovery_flags_are_opt_in_and_require_event_monitor(tmp_path):
    import json
    import pytest
    from consoleagent.config import ConfigError, load
    config = tmp_path / 'config.json'
    base = {'api_url': 'https://api.invalid', 'agent_token': 'token', 'api_to_agent_token': 'token'}
    config.write_text(json.dumps(base), encoding='utf-8')
    loaded = load(config)
    assert not loaded.ps5_recovery_ai_enabled
    assert not loaded.ps5_controller_disconnect_trigger_enabled
    config.write_text(json.dumps({**base, 'ps5_recovery_ai_enabled': True}), encoding='utf-8')
    with pytest.raises(ConfigError):
        load(config)
    config.write_text(json.dumps({**base, 'ps5_controller_disconnect_trigger_enabled': True}), encoding='utf-8')
    with pytest.raises(ConfigError):
        load(config)


def test_failed_recovery_releases_player_input(monkeypatch):
    from types import SimpleNamespace
    from test_job_isolation import runtime
    rt, link = runtime(monkeypatch)
    rt.session_id = 's'
    link._on = True
    rt.job = None
    rt._screen_recovery = {'state': 'failed'}
    calls = []
    monkeypatch.setattr(rt, 'ensure_pad', lambda: SimpleNamespace(apply=lambda command: calls.append(command)))
    rt.input('s', {'type': 'button', 'name': 'cross', 'pressed': True})
    assert len(calls) == 1


def test_expired_guard_releases_player_input(monkeypatch):
    import threading
    import time
    from types import SimpleNamespace
    from test_job_isolation import runtime
    rt, link = runtime(monkeypatch)
    rt.session_id, rt.job, link._on = 's', None, True
    rt._screen_recovery = {'session': 's', 'state': 'checking', 'deadline': time.monotonic() - 1,
                           'stop': threading.Event(), 'connected': threading.Event()}
    calls = []
    monkeypatch.setattr(rt, 'ensure_pad', lambda: SimpleNamespace(apply=lambda command: calls.append(command)))
    rt.input('s', {'type': 'button', 'name': 'cross', 'pressed': True})
    assert len(calls) == 1
    assert rt._screen_recovery['state'] == 'released'


def test_stabilizes_before_two_other_reads_and_before_final():
    waits = []
    readings = iter([('game', 'high'), ('other', 'high'), ('other', 'high'), ('game', 'high')])
    result = verify_recovery('before', lambda: 'frame', lambda _: next(readings), lambda: True,
                             lambda: True, lambda: True, settle=lambda seconds: waits.append(seconds) or True)
    assert result == 'confirmed' and waits == [3, 3, 15]


def test_leave_and_return_preserves_guard_only_until_deadline(monkeypatch):
    import threading
    import time
    from types import SimpleNamespace
    from test_job_isolation import runtime, target
    rt, _ = runtime(monkeypatch)
    rt.cfg.ps5_recovery_ai_enabled = True
    monkeypatch.setattr(rt, 'MONITOR_INTERVAL', 100)
    rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid'})
    assert rt.start_session('s')[0]
    guard = {'session': 's', 'state': 'checking', 'deadline': time.monotonic() + 30,
             'stop': threading.Event(), 'connected': threading.Event()}
    rt._screen_recovery = guard
    rt._exit_target, rt._exit_title_id = target(), 'PPSA00001'
    rt._reopen_attempts, rt._reopen_requests = 1, {'existing'}
    try:
        rt.revoke('s')
        assert rt._screen_recovery is guard and guard['stop'].is_set()
        rt.revoke('s')
        assert rt.start_session('s')[0]
        assert rt._screen_recovery is guard and guard['state'] == 'checking'
        assert rt._exit_title_id == 'PPSA00001'
        assert rt._reopen_attempts == 1 and rt._reopen_requests == {'existing'}
        calls = []
        monkeypatch.setattr(rt, 'ensure_pad', lambda: SimpleNamespace(apply=lambda command: calls.append(command)))
        rt.input('s', {'type': 'button', 'name': 'cross', 'pressed': True})
        assert not calls
        rt._screen_recovery_timeout(guard)
        rt.input('s', {'type': 'button', 'name': 'cross', 'pressed': True})
        assert len(calls) == 1
    finally:
        rt.revoke('s')


def test_timeout_interrupts_inflight_guard_and_releases():
    import threading
    from test_job_isolation import runtime
    from _pytest.monkeypatch import MonkeyPatch
    with MonkeyPatch.context() as monkeypatch:
        rt, _ = runtime(monkeypatch)
        rt.session_id = 's'
        guard = {'session': 's', 'state': 'reopening', 'stop': threading.Event(), 'connected': threading.Event()}
        rt._screen_recovery = guard
        rt._screen_recovery_timeout(guard)
        assert guard['state'] == 'released' and guard['stop'].is_set()


def test_short_unregistered_outage_does_not_keep_control(monkeypatch):
    import threading
    from types import SimpleNamespace
    from PIL import Image
    from consoleagent import ps5_recovery
    from test_job_isolation import runtime
    rt, link = runtime(monkeypatch)
    rt.session_id, rt.job, link._on = 's', None, True
    guard = {'session': 's', 'sequence': 5, 'state': 'checking', 'stop': threading.Event(),
             'connected': threading.Event(), 'target': None, 'title': ''}
    rt._screen_recovery = guard
    monkeypatch.setattr(ps5_recovery, 'classify_frame', lambda *a: None)
    rt._run_screen_recovery(guard, Image.new('RGB', (8, 8)))
    assert guard['state'] == 'released'
    calls = []
    monkeypatch.setattr(rt, 'ensure_pad', lambda: SimpleNamespace(apply=lambda command: calls.append(command)))
    rt.input('s', {'type': 'button', 'name': 'cross', 'pressed': True})
    assert len(calls) == 1


def test_retry_missing_frame_after_reopen_before_releasing():
    readings = iter([('game', 'high'), ('other', 'high'), ('other', 'high'), ('game', 'high')])
    frames = iter(['frame1', 'frame2', None, 'settled'])
    waits = []
    result = verify_recovery('before', lambda: next(frames), lambda _: next(readings), lambda: True,
                             lambda: True, lambda: True, settle=lambda seconds: waits.append(seconds) or True)
    assert result == 'confirmed' and waits == [3, 3, 15, 1]


def test_inconclusive_image_after_reopen_releases_input(monkeypatch):
    import threading
    from types import SimpleNamespace
    from PIL import Image
    from consoleagent.runtime import ConsoleRuntime
    from consoleagent import ps5_recovery
    class Link:
        running = True
        counter = 0
        @property
        def last_video_at(self):
            self.counter += 1
            return self.counter
        def frame(self):
            return SimpleNamespace(ok=True, image=Image.new('RGB', (8, 8), 'blue'))
    rt = ConsoleRuntime.__new__(ConsoleRuntime)
    rt._lock, rt.cfg, rt.session_id, rt._retired_sessions = threading.RLock(), SimpleNamespace(), 's', {}
    rt.d = SimpleNamespace(link=Link())
    guard = {'session': 's', 'sequence': 7, 'state': 'checking', 'stop': threading.Event(),
             'connected': threading.Event(), 'target': object(), 'title': 'PPSA00001'}
    guard['connected'].set()
    monkeypatch.setattr(guard['stop'], 'wait', lambda seconds: False)
    rt._screen_recovery = guard
    rt._job_event = lambda *a, **kw: None
    decisions = iter([('game', 'high'), ('other', 'high'), ('other', 'high'), ('uncertain', 'low')])
    monkeypatch.setattr(ps5_recovery, 'classify_frame', lambda *a: next(decisions))
    calls = []
    rt._reopen_ps5_on_request = lambda *a, **kw: calls.append('open') or True
    rt._run_screen_recovery(guard, Image.new('RGB', (8, 8)))
    assert calls == ['open'] and guard['state'] == 'released' and guard['stop'].is_set()


def test_final_retirement_clears_detached_guard(monkeypatch):
    import threading
    import time
    from test_job_isolation import runtime
    rt, _ = runtime(monkeypatch)
    rt.session_id = 's'
    guard = {'session': 's', 'state': 'checking', 'deadline': time.monotonic() + 30,
             'stop': threading.Event(), 'connected': threading.Event()}
    rt._screen_recovery = guard
    rt.revoke('s')
    assert rt._screen_recovery is guard
    rt.retire_session('s')
    assert rt._screen_recovery is None and guard['state'] == 'released'


def test_unrecorded_outage_403_exhaustion_releases_input(monkeypatch):
    import threading
    from types import SimpleNamespace
    from PIL import Image
    from consoleagent import ps5_recovery
    from test_job_isolation import runtime
    rt, link = runtime(monkeypatch)
    rt.cfg.api_url = 'https://api.invalid'
    rt.session_id, rt.job, link._on = 's', None, True
    guard = {'session': 's', 'sequence': 9, 'state': 'checking', 'stop': threading.Event(),
             'connected': threading.Event(), 'target': None, 'title': ''}
    rt._screen_recovery = guard
    calls = []
    def denied(*args, **kwargs):
        calls.append(1)
        return SimpleNamespace(status_code=403)
    original = ps5_recovery.classify_frame
    monkeypatch.setattr(ps5_recovery, 'classify_frame',
        lambda *args: original(*args, request=denied, sleep=lambda _: None))
    rt._run_screen_recovery(guard, Image.new('RGB', (8, 8)))
    assert len(calls) == 10 and guard['state'] == 'released'
    applied = []
    monkeypatch.setattr(rt, 'ensure_pad', lambda: SimpleNamespace(apply=lambda command: applied.append(command)))
    rt.input('s', {'type': 'button', 'name': 'cross', 'pressed': True})
    assert len(applied) == 1


def test_failed_worker_start_releases_input(monkeypatch, tmp_path):
    import threading
    from types import SimpleNamespace
    from PIL import Image
    from consoleagent.ps5_disconnect import DisconnectObserver
    from test_job_isolation import runtime
    rt, link = runtime(monkeypatch)
    rt.cfg.ps5_recovery_ai_enabled = True
    rt.session_id, rt._outage_sequence = 's', 2
    rt._exit_target, rt._exit_title_id = object(), 'PPSA00001'
    observer = DisconnectObserver(True, False, root=tmp_path, memory_frames=True)
    rt._disconnect_observer = observer
    image = Image.new('RGB', (8, 8))
    monkeypatch.setattr(link, 'frame', lambda: SimpleNamespace(ok=True, image=image))
    state = {'streaming': True}
    monkeypatch.setattr(rt, 'stream_status', lambda: state)
    monkeypatch.setattr(rt, '_drop_pad', lambda: None)
    monkeypatch.setattr(rt, '_job_event', lambda *a, **kw: None)
    monkeypatch.setattr(threading.Thread, 'start', lambda self: (_ for _ in ()).throw(RuntimeError('unavailable')))
    rt._poll_ps5_disconnect('s')
    state['streaming'] = False
    rt._poll_ps5_disconnect('s')
    assert rt._screen_recovery['state'] == 'released'
    observer.close()


def test_expired_guard_cannot_issue_cloud_reopen(monkeypatch):
    import threading
    import time
    from dataclasses import replace
    from test_job_isolation import runtime, target
    rt, link = runtime(monkeypatch)
    rt.cfg.ps5_reconnect_reopen_enabled = True
    rt.cfg.ps5_cloud_launch_enabled = True
    t = replace(target(), platform='PS5')
    rt.session_id, rt.job, link._on = 's', None, True
    rt._exit_target, rt._exit_title_id = t, 'PPSA00001'
    guard = {'session': 's', 'state': 'checking', 'deadline': time.monotonic() - 1,
             'stop': threading.Event(), 'connected': threading.Event()}
    rt._screen_recovery = guard
    monkeypatch.setattr(rt, '_cloud_launcher', lambda *args: (_ for _ in ()).throw(AssertionError('launch')))
    assert not rt._reopen_ps5_on_request('s', t, 'PPSA00001', 'request1', guard=guard)


def test_revoke_preserves_original_behavior_with_flag_off(monkeypatch):
    from test_job_isolation import runtime, target
    rt, _ = runtime(monkeypatch)
    rt.session_id = 's'
    rt._exit_target, rt._exit_title_id = target(), 'PPSA00001'
    rt.revoke('s')
    assert rt._detached_exit is None and rt._exit_target is None and rt._exit_title_id == ''


def test_each_reading_and_stop_reason_is_logged_without_image(caplog):
    caplog.set_level('INFO', logger='consoleagent.ps5_recovery')
    decisions = iter([('game', 'high'), ('other', 'high'), ('other', 'high')])
    result = verify_recovery('quadro-secreto', lambda: 'quadro-secreto', lambda _: next(decisions),
                             lambda: False, lambda: True, lambda: True)
    assert result == 'failed'
    assert [r.getMessage() for r in caplog.records] == [
        'event=ps5_screen_recovery.reading stage=before screen=game confidence=high',
        'event=ps5_screen_recovery.reading stage=after_reconnect screen=other confidence=high',
        'event=ps5_screen_recovery.reading stage=confirm_other screen=other confidence=high',
        'event=ps5_screen_recovery.stopped reason=reopen_refused_or_unconfirmed',
    ]


def test_provider_without_answer_is_logged_as_none(caplog):
    caplog.set_level('INFO', logger='consoleagent.ps5_recovery')
    assert verify_recovery('before', lambda: 'frame', lambda _: None,
                           lambda: True, lambda: True, lambda: True) == 'failed'
    assert caplog.records[0].getMessage() == (
        'event=ps5_screen_recovery.reading stage=before screen=none confidence=none')


def _reopen_run(remaining):
    waits = []
    decisions = iter([('game', 'high'), ('other', 'high'), ('other', 'high'), ('game', 'high')])
    calls = []

    def classify(_):
        calls.append(1)
        return next(decisions)

    result = verify_recovery('before', lambda: 'frame', classify, lambda: True, lambda: True, lambda: True,
                             settle=lambda seconds: waits.append(seconds) or True, remaining=remaining)
    assert result == 'confirmed' and len(calls) == 4
    return waits


def test_waits_longer_after_reopen_before_the_single_final_reading():
    assert _reopen_run(lambda: 90.0) == [3, 3, 15]


def test_wait_after_reopen_shrinks_to_fit_the_total_deadline():
    assert _reopen_run(lambda: 22.0) == [3, 3, 10]
    assert _reopen_run(lambda: 4.0) == [3, 3, 5]


def test_runtime_worker_waits_longer_after_reopen(monkeypatch):
    import threading
    from consoleagent import ps5_recovery
    from test_job_isolation import runtime
    rt, _ = runtime(monkeypatch)
    seen = {}

    def fake(before, frame, classify, reopen, reconnect, alive, *, settle, remaining, check_title=None):
        seen['left'] = remaining()
        return 'failed'

    monkeypatch.setattr(ps5_recovery, 'verify_recovery', fake)
    import time
    guard = {'session': 's', 'sequence': 1, 'state': 'checking', 'stop': threading.Event(),
             'connected': threading.Event(), 'target': None, 'title': '', 'deadline': time.monotonic() + 60}
    rt.session_id, rt._screen_recovery = 's', guard
    rt._run_screen_recovery(guard, 'before')
    assert 55 < seen['left'] <= 60


def test_reported_screen_state_is_logged_only_when_it_changes(caplog):
    from types import SimpleNamespace
    from consoleagent.ps5_recovery import log_reported_state
    caplog.set_level('INFO', logger='consoleagent.ps5_recovery')
    rt = SimpleNamespace()
    for state in (None, 'checking', 'checking', 'confirmed', None):
        log_reported_state(rt, state)
    assert [r.getMessage() for r in caplog.records] == [
        'event=ps5_screen_recovery.reported state=checking',
        'event=ps5_screen_recovery.reported state=confirmed',
        'event=ps5_screen_recovery.reported state=none',
    ]
