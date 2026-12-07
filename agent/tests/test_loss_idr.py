from types import SimpleNamespace as NS
import threading
import pytest
from consoleagent.links import DirectLink, _IdrLimiter
from pyremoteplay.av import AVStream
from test_fec import video_units


def test_backoff_and_stability():
    limiter = _IdrLimiter()
    assert limiter.admit(0, True)
    for now in (0.1, 0.9):
        assert not limiter.admit(now, True)
    assert limiter.admit(1, True)
    assert not limiter.admit(2, False)  # PLI shares the same limit
    assert limiter.admit(3, True)
    assert not limiter.admit(6.9, True)
    assert limiter.admit(7, True)
    assert limiter.admit(23, True)  # 16 s without loss restores minimum
    assert limiter.admit(24, True)


def test_concurrent_burst():
    limiter = _IdrLimiter()
    results = []
    threads = [threading.Thread(target=lambda: results.append(limiter.admit(10, True))) for _ in range(80)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(results) == 1


@pytest.mark.parametrize('mode,expected', [('complete', 0), ('recovered', 0), ('failed', 1), ('insufficient', 1), ('absent', 1)])
def test_loss_after_assembly(mode, expected):
    losses = []
    stream = AVStream('video', b'', lambda _: None, lambda *args: None,
                      callback_loss=lambda: losses.append(True))
    first, _ = video_units(frame=1)
    for packet in first[:3]:
        stream.handle(packet)
    packets, _ = video_units(frame=3 if mode == 'absent' else 2)
    if mode == 'failed':
        stream._fec_decode = lambda *args: (_ for _ in ()).throw(ValueError('bad parity'))
    selected = packets[:3] if mode in ('complete', 'absent') else packets[1:] if mode in ('recovered', 'failed') else packets[2:3]
    for packet in selected:
        stream.handle(packet)
    later, _ = video_units(frame=5)
    stream.handle(later[0])
    assert len(losses) == expected


@pytest.mark.parametrize('invalid', ['stopped', 'replaced', 'session', 'disabled', 'closed_loop'])
def test_session_dispatch_guard(monkeypatch, invalid):
    from remoteplay.media import idr
    sent, queued = [], []
    monkeypatch.setattr(idr, 'send_idr_request', sent.append)
    link = DirectLink(idr_on_loss_enabled=invalid != 'disabled')
    session = NS(stream=object(), is_stopped=False)
    receiver = NS(_session=session, idr_limiter=_IdrLimiter())
    link.receiver = receiver
    link._loop = NS(is_running=lambda: True, call_soon_threadsafe=queued.append)
    if invalid == 'closed_loop':
        link._loop.call_soon_threadsafe = lambda fn: (_ for _ in ()).throw(RuntimeError())
    link._request_idr(receiver, loss=True)
    if invalid == 'stopped':
        session.is_stopped = True
    elif invalid == 'replaced':
        link.receiver = object()
    elif invalid == 'session':
        receiver._session = NS(stream=object(), is_stopped=False)
    for fn in queued:
        fn()
    assert not sent


def test_delayed_dispatch_does_not_queue_or_send_burst():
    limiter = _IdrLimiter()
    assert limiter.queue(0, True)
    for now in (1, 2, 3, 8):
        assert not limiter.queue(now, True)
    limiter.dispatched(10)
    assert not limiter.queue(10.1, False)
    assert limiter.queue(11, True)


def test_stable_reset_preserves_one_second_after_pli():
    limiter = _IdrLimiter()
    assert limiter.admit(0, True)
    assert limiter.admit(15.9, False)
    assert not limiter.admit(16, True)
    assert limiter.admit(16.9, True)


def test_receiver_loss_sends_on_session_loop(monkeypatch):
    from consoleagent.links import _make_receiver
    from pyremoteplay.receiver import AVReceiver
    from remoteplay.media import idr
    from consoleagent.media_telemetry import VideoDiagnostics
    queued, sent = [], []
    monkeypatch.setattr(idr, 'send_idr_request', sent.append)
    link = DirectLink(video_diagnostics_enabled=True)
    receiver = _make_receiver(AVReceiver, on_video_loss=lambda r: link._request_idr(r, loss=True))
    session = NS(stream=object(), is_stopped=False)
    receiver._session = session
    link.receiver = receiver
    link._loop = NS(is_running=lambda: True, call_soon_threadsafe=queued.append)
    for _ in range(50):
        receiver.video_loss()
    assert len(queued) == 1 and not sent
    queued.pop()()
    assert sent == [session.stream]
    row = link.video_diagnostics.snapshot()
    assert row['idr_loss_notifications'] == 50
    assert row['idr_limited'] == 49 and row['idr_enviado'] == 1


def test_config_boolean(tmp_path):
    import json
    from consoleagent.config import load, ConfigError
    path = tmp_path / 'config.json'
    raw = json.loads((__import__('pathlib').Path(__file__).parents[1] / 'config.example.json').read_text())
    raw.update(agent_token='test', api_to_agent_token='test')
    for value in (True, False):
        raw['remoteplay_idr_on_loss_enabled'] = value
        path.write_text(json.dumps(raw))
        assert load(path).remoteplay_idr_on_loss_enabled is value
    for value in ('false', 0, 1, None):
        raw['remoteplay_idr_on_loss_enabled'] = value
        path.write_text(json.dumps(raw))
        with pytest.raises(ConfigError, match='remoteplay_idr_on_loss_enabled'):
            load(path)


def test_synchronous_rejection_does_not_duplicate_track_report():
    link = DirectLink()
    receiver = NS(_session=NS(stream=object(), is_stopped=False), idr_limiter=_IdrLimiter())
    link.receiver = receiver
    queued, reports = [], []
    link._loop = NS(is_running=lambda: True, call_soon_threadsafe=queued.append)
    assert link._request_idr(receiver, report=reports.append) == 'agendado'
    assert link._request_idr(receiver, report=reports.append) == 'ignorado'
    assert reports == []  # Track records synchronous return; callback reports only dispatched sends.
