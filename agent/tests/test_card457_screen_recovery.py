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


def test_failed_confirmation_keeps_block():
    decisions = iter([('game', 'high'), ('other', 'high'), ('other', 'high'), ('other', 'high')])
    result = verify_recovery('before', lambda: 'frame', lambda _: next(decisions),
                             lambda: True, lambda: True, lambda: True)
    assert result == 'failed'


def test_lost_session_or_failed_reconnection_fails_closed():
    calls = []
    result = verify_recovery('before', lambda: 'frame', lambda _: ('game', 'high'),
                             lambda: calls.append('open'), lambda: False, lambda: True)
    assert result == 'failed' and not calls


def test_runtime_blocks_player_input_until_positive_confirmation(monkeypatch):
    from test_job_isolation import runtime
    rt, link = runtime(monkeypatch)
    rt.session_id = 's'
    link._on = True
    rt.job = None
    rt._screen_recovery = {'state': 'failed'}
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
    assert guard['state'] == 'failed'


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
    assert launched == ['ps5-screen-recovery']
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
