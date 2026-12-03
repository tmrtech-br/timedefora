"""Regressões offline BUG-0068: loop dono do UDP e preparo sem imagem viva."""
import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from consoleagent.links import DirectLink, LinkError
from pyremoteplay.stream import RPStream


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['feedback', 'data', 'congestion'])
async def test_packet_build_and_udp_write_use_session_loop(monkeypatch, kind):
    owner = threading.get_ident()
    session = SimpleNamespace(host='127.0.0.1', loop=asyncio.get_running_loop(), type='PS5')
    stream = RPStream(session, asyncio.Event())
    calls = []

    class Packet:
        def __init__(self, *args, **kwargs):
            calls.append(('build', threading.get_ident()))

        def bytes(self, *args):
            return b'feedback'

    class Transport:
        def is_closing(self):
            return False

        def sendto(self, *args):
            calls.append(('write', threading.get_ident()))

    packet_name = {'feedback': 'FeedbackPacket', 'data': 'Packet', 'congestion': 'CongestionPacket'}[kind]
    monkeypatch.setattr('pyremoteplay.stream.' + packet_name, Packet)
    stream._protocol = RPStream.Protocol(stream)
    stream._protocol.connection_made(Transport())
    send, args = {'feedback': (stream.send_feedback, (0, 1)),
                  'data': (stream.send_data, (b'data', 1, 2)),
                  'congestion': (stream.send_congestion, (1, 0))}[kind]
    await asyncio.to_thread(send, *args)
    assert calls == [('build', owner), ('write', owner)]


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['lost', 'error', 'write', 'closing'])
async def test_transport_failure_stops_session_and_blocks_followup(failure):
    session = SimpleNamespace(host='127.0.0.1', loop=asyncio.get_running_loop(), error='')
    stop = asyncio.Event()
    session.stop = Mock(side_effect=stop.set)
    stream = RPStream(session, stop)
    transport = Mock()
    transport.is_closing.return_value = failure == 'closing'
    protocol = RPStream.Protocol(stream)
    protocol.connection_made(transport)
    if failure == 'lost':
        protocol.connection_lost(None)
    elif failure == 'error':
        protocol.error_received(OSError('synthetic'))
    else:
        transport.sendto.side_effect = OSError('synthetic')
        with pytest.raises(ConnectionError, match=r'Queda de conexão'):
            protocol.sendto(b'x', ('127.0.0.1', 1))
    await asyncio.sleep(0)
    assert stop.is_set()
    assert 'conexão' in session.error
    transport.sendto.reset_mock()
    with pytest.raises(ConnectionError):
        protocol.sendto(b'blind', ('127.0.0.1', 1))
    transport.sendto.assert_not_called()
    assert session.stop.call_count == 1


@pytest.mark.parametrize('platform', ['PS4', 'PS5'])
@pytest.mark.parametrize('failure', ['transport', 'frozen', 'no_video'])
def test_automation_blocks_without_poisoning_player_session(monkeypatch, platform, failure):
    from consoleagent import links, media
    monkeypatch.setattr(links, '_luma', lambda frame: None)
    monkeypatch.setattr(media, 'frame_from_luma', lambda *args: media.Frame(True, 'live'))
    link = DirectLink()
    controller = Mock()
    session = SimpleNamespace(is_stopped=failure == 'transport', error='', type=platform)
    link.device = SimpleNamespace(session=session, connected=True, controller=controller)
    link.receiver = SimpleNamespace(last_video_at=time.monotonic() - 3,
                                    created_at=time.monotonic() - 40, latest_video=Mock())
    if failure == 'no_video':
        link.receiver.last_video_at = 0
    pad = link.new_pad()
    with pytest.raises(LinkError):
        pad.press('cross')
    controller.button.assert_not_called()
    frame = link.frame()  # Public media API never raises on disconnection.
    if failure == 'frozen':
        assert link.running and frame.ok
        assert not link.error
        pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
        controller.button.assert_called_once_with('CROSS', 'press')
        link.receiver.last_video_at = time.monotonic()
        monkeypatch.setattr(links.time, 'sleep', lambda _: None)
        pad.press('cross')  # No reconnection is needed when video resumes.
        assert link.running
    else:
        assert not link.running and not frame.ok
        with pytest.raises(LinkError):
            pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
        controller.button.assert_not_called()

@pytest.mark.asyncio
async def test_normal_shutdown_still_sends_disconnect():
    session = SimpleNamespace(host='127.0.0.1', loop=asyncio.get_running_loop())
    stream = RPStream(session, asyncio.Event())
    transport = Mock()
    transport.is_closing.return_value = False
    stream._protocol = RPStream.Protocol(stream)
    stream._protocol.connection_made(transport)
    stream._disconnect = lambda: stream._protocol.sendto(b'disconnect', ('127.0.0.1', 1))
    stream.stop()
    transport.sendto.assert_called_once_with(b'disconnect', ('127.0.0.1', 1))
    transport.close.assert_called_once()


@pytest.mark.parametrize('platform', ['PS4', 'PS5'])
@pytest.mark.parametrize('when', ['screen', 'recognition_error'])
def test_runtime_reports_connection_failure_before_screen_error(monkeypatch, platform, when):
    from consoleagent import standard_flow
    from consoleagent.runtime import ConsoleRuntime
    link = DirectLink()
    link.device = SimpleNamespace(session=SimpleNamespace(is_stopped=False), connected=True)
    link.receiver = SimpleNamespace(last_video_at=time.monotonic(), latest_video=Mock())
    runtime = SimpleNamespace(
        d=SimpleNamespace(discover=None),
        cfg=SimpleNamespace(screen_guard_enabled=False, game_settle_seconds=0),
        link=link, ensure_pad=lambda: None, woke=False, _sleep=lambda _: None,
        _focused_name=lambda: '', _screen_text=lambda: [])

    def opened(*args, **kwargs):
        link.device.session.is_stopped = True
        if when == 'screen':
            kwargs['screen']()
        raise standard_flow.PS5FlowError('PS5: tela não reconhecida')

    monkeypatch.setattr(standard_flow, 'open_game', opened)
    target = SimpleNamespace(platform=platform, local_host='', direct=False, psn_account_id='')
    with pytest.raises(LinkError, match='Queda de conexão'):
        ConsoleRuntime._standard_open(runtime, target, SimpleNamespace(), {}, 'Synthetic')


@pytest.mark.asyncio
async def test_expired_feedback_cannot_run_later(monkeypatch):
    from concurrent.futures import Future

    class Expired(Future):
        def result(self, timeout=None):
            raise TimeoutError()

    loop = asyncio.get_running_loop()
    schedule = loop.call_soon_threadsafe
    delayed = []

    def intercept(callback, *args, **kwargs):
        if getattr(callback, '__name__', '') == 'invoke':
            delayed.append(callback)
            return None
        return schedule(callback, *args, **kwargs)

    monkeypatch.setattr(loop, 'call_soon_threadsafe', intercept)
    monkeypatch.setattr('pyremoteplay.stream.Future', Expired)
    session = SimpleNamespace(host='127.0.0.1', loop=asyncio.get_running_loop(), error='')
    stop = asyncio.Event()
    session.stop = Mock(side_effect=stop.set)
    stream = RPStream(session, stop)
    transport = Mock()
    transport.is_closing.return_value = False
    protocol = RPStream.Protocol(stream)
    protocol.connection_made(transport)
    with pytest.raises(ConnectionError, match='expirou'):
        await asyncio.to_thread(protocol.sendto, b'expired', ('127.0.0.1', 1))
    await asyncio.sleep(0)
    assert len(delayed) == 1
    delayed[0]()
    transport.sendto.assert_not_called()
    assert stop.is_set()


def test_initial_video_wait_keeps_existing_grace_period():
    link = DirectLink()
    link.device = SimpleNamespace(session=SimpleNamespace(is_stopped=False), connected=True)
    link.receiver = SimpleNamespace(last_video_at=0, created_at=time.monotonic(), latest_video=None)
    assert link.running
    assert not link.frame().ok
    assert link.running


@pytest.mark.parametrize('failure', ['video_pause', 'dead_transport'])
def test_reset_is_best_effort_and_never_raises(failure):
    link = DirectLink()
    controller = Mock()
    link.device = SimpleNamespace(session=SimpleNamespace(is_stopped=failure == 'dead_transport'),
                                  connected=True, controller=controller)
    link.receiver = SimpleNamespace(last_video_at=time.monotonic() - 3)
    pad = link.new_pad()
    pad._pressed.update(('cross', 'circle'))
    controller.button.side_effect = ConnectionError('dead transport')
    controller.stick.side_effect = ConnectionError('dead transport')
    pad.reset()
    assert {call.args for call in controller.button.call_args_list} == {
        ('CROSS', 'release'), ('CIRCLE', 'release')}
    assert controller.stick.call_count == 2
    assert not pad._pressed
    pad.close()


def test_nonfatal_diagnostic_does_not_change_running():
    link = DirectLink()
    link.device = SimpleNamespace(session=SimpleNamespace(is_stopped=False), connected=True)
    link.receiver = SimpleNamespace(last_video_at=time.monotonic())
    link.error = 'progress or diagnostic only'
    assert link.running


def test_full_video_timeout_remains_fatal_until_reconnect():
    link = DirectLink()
    link.device = SimpleNamespace(session=SimpleNamespace(is_stopped=False), connected=True)
    link.receiver = SimpleNamespace(last_video_at=time.monotonic() - link.STALE_SECONDS - 1)
    assert not link.running
    link.receiver.last_video_at = time.monotonic()
    assert not link.running


@pytest.mark.asyncio
async def test_stop_does_not_join_worker_waiting_for_session_loop(monkeypatch):
    from pyremoteplay.session import Session
    loop = asyncio.get_running_loop()
    session = Session('127.0.0.1', {}, loop=loop)
    session._stop_event = asyncio.Event()
    session._state = Session.State.RUNNING
    executor = session._thread_executor
    stream = RPStream(session, session.stop_event)
    session._stream = stream
    transport = Mock()
    transport.is_closing.return_value = False
    transport.close.side_effect = lambda: setattr(transport.is_closing, 'return_value', True)
    protocol = RPStream.Protocol(stream)
    protocol.connection_made(transport)
    stream._protocol = protocol
    stream._disconnect = Mock()
    queued = threading.Event()
    schedule = loop.call_soon_threadsafe

    def intercept(callback, *args, **kwargs):
        handle = schedule(callback, *args, **kwargs)
        if getattr(callback, '__name__', '') == 'invoke':
            queued.set()
        return handle

    monkeypatch.setattr(loop, 'call_soon_threadsafe', intercept)
    pending = executor.submit(protocol.sendto, b'pending', ('127.0.0.1', 1))
    try:
        assert queued.wait(1)  # Keep the owner loop busy until send is queued.
        started = time.monotonic()
        session.stop()
        elapsed = time.monotonic() - started
        with pytest.raises(ConnectionError):
            await asyncio.wait_for(asyncio.wrap_future(pending), 1)
        assert elapsed < .5
        transport.sendto.assert_not_called()
        assert session.is_stopped
    finally:
        session.stop()
        await asyncio.to_thread(executor.shutdown, wait=True)


def test_paid_session_survives_three_second_video_pause(monkeypatch):
    from consoleagent import links, media
    from consoleagent.config import AgentConfig
    from consoleagent.runtime import ConsoleRuntime, Deps
    monkeypatch.setattr(links, '_luma', lambda frame: None)
    monkeypatch.setattr(media, 'frame_from_luma', lambda *args: media.Frame(True, 'live'))
    link = DirectLink()
    controller = Mock()
    link.device = SimpleNamespace(session=SimpleNamespace(is_stopped=False), connected=True, controller=controller)
    link.receiver = SimpleNamespace(last_video_at=time.monotonic(), latest_video=Mock())
    rt = ConsoleRuntime(AgentConfig('http://offline', 'test', 'test'), Deps(link=link))
    monkeypatch.setattr(rt, 'MONITOR_INTERVAL', 100)
    assert rt.start_session('paid-session')[0]
    pad = rt.pad
    controller.button.reset_mock()
    try:
        link.receiver.last_video_at = time.monotonic() - 3
        with pytest.raises(LinkError):
            pad.press('cross')
        rt.input('paid-session', {'type': 'button', 'name': 'cross', 'pressed': True})
        state = rt.stream_status()
        assert state['streaming'] and state['remote_connected'] and state['session_active']
        assert not state['outages'] and rt.pad is pad
        controller.button.assert_called_once_with('CROSS', 'press')
        assert not link.error
    finally:
        rt.revoke('paid-session')


def test_scripted_recognition_explicitly_checks_automation_video():
    from consoleagent.runtime import Screen
    link = DirectLink()
    link.device = SimpleNamespace(session=SimpleNamespace(is_stopped=False), connected=True)
    link.receiver = SimpleNamespace(last_video_at=time.monotonic() - 3)
    link.frame = Mock(return_value=SimpleNamespace(ok=True, image=object()))
    with pytest.raises(LinkError):
        Screen(link)._image()
    link.frame.assert_not_called()
    assert link.running and not link.error


@pytest.mark.asyncio
async def test_device_shutdown_waits_for_worker_cleanup_without_blocking_loop():
    from consoleagent.links import _shutdown_device
    from pyremoteplay.session import Session
    loop = asyncio.get_running_loop()
    session = Session('127.0.0.1', {}, loop=loop)
    session._stop_event = asyncio.Event()
    session._state = Session.State.RUNNING
    executor = session._thread_executor
    release = threading.Event()
    entered = threading.Event()

    def worker():
        entered.set()
        assert release.wait(2)

    pending = executor.submit(worker)
    assert entered.wait(1)
    dev = SimpleNamespace(session=session, controller=Mock(), disconnect=session.stop)
    loop.call_later(.45, release.set)
    try:
        await asyncio.wait_for(_shutdown_device(dev), 1.5)
        assert pending.done()
        pending.result()
        assert session.is_stopped
    finally:
        release.set()
        session.stop()
        await asyncio.to_thread(executor.shutdown, wait=True)
