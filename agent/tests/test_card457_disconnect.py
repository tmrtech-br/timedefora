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
