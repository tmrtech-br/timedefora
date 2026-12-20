from types import SimpleNamespace
from PIL import Image

from consoleagent.ps5_disconnect import DisconnectObserver


def test_disabled_never_reads_frames_or_emits(tmp_path):
    o = DisconnectObserver(False, False, root=tmp_path)
    calls = []
    for streaming in (True, False, False, True):
        o.observe(streaming, lambda: calls.append(1))
    assert calls == [] and list(tmp_path.iterdir()) == []


def test_one_event_per_outage_and_local_capture(tmp_path):
    o = DisconnectObserver(True, True, root=tmp_path)
    image = Image.new('RGB', (16, 16), 'red')
    frame = lambda: SimpleNamespace(ok=True, image=image)
    assert o.observe(True, frame) is None
    assert o.observe(False, frame) == 'disconnected'
    assert o.observe(False, frame) is None
    assert o.observe(True, frame) == 'reconnected'
    assert len(list(tmp_path.glob('*/antes.png'))) == 1
    assert len(list(tmp_path.glob('*/depois.png'))) == 1
    o.close()
    assert list(tmp_path.iterdir()) == []


def test_no_previously_valid_frame_does_not_invent_capture(tmp_path):
    o = DisconnectObserver(True, True, root=tmp_path)
    assert o.observe(False, lambda: None) == 'disconnected'
    o.observe(True, lambda: SimpleNamespace(ok=False, image=None))
    assert not list(tmp_path.glob('**/*.png'))
    o.close()


def test_reopen_requires_flag_and_confirms_only_launcher_success(monkeypatch):
    import threading
    from consoleagent.runtime import ConsoleRuntime, Target
    from consoleagent import presence_app, standard_flow
    from consoleagent.presence import Presence
    t = Target('c', 'internet_psn', None, 'PS5', 'id', 'ps5', psn_account_id='account')
    rt = ConsoleRuntime.__new__(ConsoleRuntime)
    rt._lock = threading.RLock()
    rt.cfg = SimpleNamespace(ps5_reconnect_reopen_enabled=False, ps5_cloud_launch_enabled=True)
    rt.session_id, rt._exit_target, rt._exit_title_id = 'session', t, 'PPSA00001'
    rt._retired_sessions, rt._exit_reopening = {}, False
    rt._exit_failed, rt.job = False, None
    rt._reopen_requests, rt._reopen_attempts, rt._reopen_last_at = set(), 0, 0.0
    rt.d = SimpleNamespace(link=SimpleNamespace(running=True))
    recorded, calls = [], []
    rt._job_event = lambda action, **kwargs: recorded.append((action, kwargs['result']))
    monkeypatch.setattr(presence_app, 'AppPresence', lambda account: object())
    monkeypatch.setattr(standard_flow, '_app_read', lambda app: None)
    def open_game(title, **kw):
        calls.append(title)
        assert kw['authorized']()
        return Presence(True, 'PPSA00001')
    rt._cloud_launcher = lambda *args: SimpleNamespace(open=open_game)
    assert not rt._reopen_ps5_on_request('session', t, 'PPSA00001', 'request1')
    assert not calls
    rt.cfg.ps5_reconnect_reopen_enabled = True
    assert not rt._reopen_ps5_on_request('session', t, 'PPSA99999', 'request1')
    assert rt._reopen_ps5_on_request('session', t, 'PPSA00001', 'request1')
    assert calls == ['PPSA00001']
    assert recorded[-1][1] == 'confirmed'
    rt._reopen_last_at -= 61
    rt._cloud_launcher = lambda *args: SimpleNamespace(open=lambda *a, **kw: None)
    assert not rt._reopen_ps5_on_request('session', t, 'PPSA00001', 'request2')
    assert recorded[-1][1] == 'inconclusive'
    assert not rt._exit_reopening


def test_reconnected_capture_waits_for_a_valid_frame(tmp_path):
    o = DisconnectObserver(True, True, root=tmp_path)
    valid = lambda: SimpleNamespace(ok=True, image=Image.new('RGB', (8, 8), 'blue'))
    invalid = lambda: SimpleNamespace(ok=False, image=None)
    o.observe(True, valid)
    o.observe(False, invalid)
    assert o.observe(True, invalid) == 'reconnected'
    assert not list(tmp_path.glob('*/depois.png'))
    o.observe(True, valid)
    assert len(list(tmp_path.glob('*/depois.png'))) == 1
    o.close()


def test_reopen_failure_and_session_revocation_remain_unconfirmed(monkeypatch):
    import threading
    from consoleagent.runtime import ConsoleRuntime, Target
    from consoleagent import presence_app, standard_flow
    from consoleagent.presence import Presence
    t = Target('c', 'internet_psn', None, 'PS5', 'id', 'ps5', psn_account_id='account')
    rt = ConsoleRuntime.__new__(ConsoleRuntime)
    rt._lock = threading.RLock()
    rt.cfg = SimpleNamespace(ps5_reconnect_reopen_enabled=True, ps5_cloud_launch_enabled=True)
    rt.session_id, rt._exit_target, rt._exit_title_id = 's', t, 'PPSA00001'
    rt._retired_sessions, rt._exit_reopening = {}, False
    rt._exit_failed, rt.job = False, None
    rt._reopen_requests, rt._reopen_attempts, rt._reopen_last_at = set(), 0, 0.0
    rt.d = SimpleNamespace(link=SimpleNamespace(running=True))
    rt._job_event = lambda *a, **kw: None
    monkeypatch.setattr(presence_app, 'AppPresence', lambda account: object())
    monkeypatch.setattr(standard_flow, '_app_read', lambda app: None)
    def revoked(*args, **kwargs):
        rt.session_id = None
        assert not kwargs['authorized']()
        return Presence(True, 'PPSA00001')
    rt._cloud_launcher = lambda *args: SimpleNamespace(open=revoked)
    assert not rt._reopen_ps5_on_request('s', t, 'PPSA00001', 'request1')
    assert not rt._exit_reopening


def test_poll_delivers_one_event_per_remote_play_loss(tmp_path):
    import threading
    from consoleagent.runtime import ConsoleRuntime
    rt = ConsoleRuntime.__new__(ConsoleRuntime)
    rt._lock = threading.RLock()
    rt.session_id = 's'
    rt.cfg = SimpleNamespace(ps5_recovery_ai_enabled=False)
    rt._screen_recovery = None
    rt._disconnect_observer = DisconnectObserver(True, False, root=tmp_path)
    rt.d = SimpleNamespace(link=SimpleNamespace(frame=lambda: None))
    state = {'streaming': True}
    rt.stream_status = lambda: state
    events = []
    rt._job_event = lambda action, **kw: events.append(action)
    rt._poll_ps5_disconnect('s')
    state['streaming'] = False
    rt._poll_ps5_disconnect('s')
    rt._poll_ps5_disconnect('s')
    state['streaming'] = True
    rt._poll_ps5_disconnect('s')
    assert events == ['ps5_remote_play.disconnected', 'ps5_remote_play.reconnected']


def test_old_capture_cleaned_when_collection_starts(tmp_path):
    import os
    import time
    old = tmp_path / 'evento-old'
    old.mkdir()
    (old / 'antes.png').write_bytes(b'synthetic')
    timestamp = time.time() - 7200
    os.utime(old, (timestamp, timestamp))
    observer = DisconnectObserver(True, True, root=tmp_path)
    assert not old.exists()
    observer.close()


def test_flags_are_disabled_by_default():
    from consoleagent.config import AgentConfig
    config = AgentConfig('http://test.invalid', 'a', 'b')
    assert not config.ps5_disconnect_events_enabled
    assert not config.ps5_disconnect_capture_enabled
    assert not config.ps5_reconnect_reopen_enabled


def test_capture_limit_and_revoke_deletes_all(tmp_path):
    o = DisconnectObserver(True, True, root=tmp_path)
    frame = lambda: SimpleNamespace(ok=True, image=Image.new('RGB', (8, 8), 'red'))
    for _ in range(8):
        o.observe(True, frame)
        o.observe(False, frame)
        o.observe(True, frame)
    assert len(list(tmp_path.glob('evento-*'))) <= 3
    o.close()
    assert not list(tmp_path.glob('evento-*'))


def test_runtime_poll_does_not_hold_runtime_lock_during_capture():
    import threading
    from consoleagent.runtime import ConsoleRuntime
    rt = ConsoleRuntime.__new__(ConsoleRuntime)
    rt._lock = threading.RLock()
    rt.session_id = 's'
    class Observer:
        def observe(self, streaming, frame):
            acquired = []
            def acquire():
                ok = rt._lock.acquire(timeout=.2)
                acquired.append(ok)
                if ok:
                    rt._lock.release()
            t = threading.Thread(target=acquire)
            t.start()
            t.join()
            assert acquired == [True]
    rt._disconnect_observer = Observer()
    rt.d = SimpleNamespace(link=SimpleNamespace(frame=lambda: None))
    rt.stream_status = lambda: {'streaming': True}
    rt._poll_ps5_disconnect('s')


def test_runtime_revoke_cleans_every_capture(monkeypatch, tmp_path):
    from test_job_isolation import runtime
    rt, _ = runtime(monkeypatch)
    observer = DisconnectObserver(True, True, root=tmp_path)
    frame = lambda: SimpleNamespace(ok=True, image=Image.new('RGB', (8, 8), 'blue'))
    for _ in range(2):
        observer.observe(True, frame)
        observer.observe(False, frame)
        observer.observe(True, frame)
    assert len(list(tmp_path.glob('evento-*'))) == 2
    rt.session_id = 's'
    rt._disconnect_observer = observer
    rt.revoke('s')
    assert list(tmp_path.glob('evento-*')) == []
    assert observer.closed


def test_reopen_deduplicates_limits_and_rejects_running_job(monkeypatch):
    import threading
    from consoleagent.runtime import ConsoleRuntime, Target
    from consoleagent import presence_app, standard_flow
    from consoleagent.presence import Presence
    t = Target('c', 'internet_psn', None, 'PS5', 'id', 'ps5', psn_account_id='account')
    rt = ConsoleRuntime.__new__(ConsoleRuntime)
    rt._lock = threading.RLock()
    rt.cfg = SimpleNamespace(ps5_reconnect_reopen_enabled=True, ps5_cloud_launch_enabled=True)
    rt.session_id, rt._exit_target, rt._exit_title_id = 's', t, 'PPSA00001'
    rt._retired_sessions, rt._exit_reopening, rt._exit_failed = {}, False, False
    rt._reopen_requests, rt._reopen_attempts, rt._reopen_last_at = set(), 0, 0.0
    rt.d = SimpleNamespace(link=SimpleNamespace(running=True))
    rt.job = SimpleNamespace(state='running')
    rt._job_event = lambda *a, **kw: None
    monkeypatch.setattr(presence_app, 'AppPresence', lambda _: object())
    monkeypatch.setattr(standard_flow, '_app_read', lambda _: None)
    calls = []
    def launch(*args, **kw):
        calls.append(1)
        return Presence(True, 'PPSA00001')
    rt._cloud_launcher = lambda *args: SimpleNamespace(open=launch)
    assert not rt._reopen_ps5_on_request('s', t, 'PPSA00001', 'r1')
    rt.job = None
    rt._exit_reopening = True
    assert not rt._reopen_ps5_on_request('s', t, 'PPSA00001', 'r1')
    rt._exit_reopening = False
    assert rt._reopen_ps5_on_request('s', t, 'PPSA00001', 'r1')
    rt._reopen_last_at -= 61
    assert not rt._reopen_ps5_on_request('s', t, 'PPSA00001', 'r1')
    assert rt._reopen_ps5_on_request('s', t, 'PPSA00001', 'r2')
    rt._reopen_last_at -= 61
    assert not rt._reopen_ps5_on_request('s', t, 'PPSA00001', 'r3')
    assert len(calls) == 2


def test_startup_cleanup_removes_only_old_event_directories(tmp_path):
    import os
    import time
    from consoleagent.ps5_disconnect import cleanup_old_captures
    old = tmp_path / 'evento-old'
    fresh = tmp_path / 'evento-fresh'
    untouched = tmp_path / 'other'
    for path in (old, fresh, untouched):
        path.mkdir()
    timestamp = time.time() - 7200
    os.utime(old, (timestamp, timestamp))
    cleanup_old_captures(tmp_path)
    assert not old.exists()
    assert fresh.exists() and untouched.exists()


def test_expiry_is_a_single_timer_and_prevents_new_writes(tmp_path):
    observer = DisconnectObserver(True, True, root=tmp_path)
    frame = lambda: SimpleNamespace(ok=True, image=Image.new('RGB', (8, 8), 'blue'))
    observer.observe(True, frame)
    observer.observe(False, frame)
    timer = observer.timer
    observer.observe(True, frame)
    observer.observe(False, frame)
    assert timer is observer.timer
    observer.expire()
    assert observer.observe(True, frame) == 'reconnected'
    assert observer.observe(False, frame) == 'disconnected'
    assert not list(tmp_path.glob('evento-*'))
    observer.close()
