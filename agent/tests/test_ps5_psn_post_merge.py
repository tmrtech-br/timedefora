"""MEL-0068 pós-merge: integração offline com as garantias do BUG-0068."""
import asyncio
import threading
import time
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from consoleagent.links import LinkError, PsnLink
from remoteplay.psn.media import _MediaTransport, open_ps4_media
from pyremoteplay.session import Session
from pyremoteplay.stream import RPStream
from pyremoteplay.receiver import AVReceiver


class ReadyReceiver(AVReceiver):
    latest_video = object()
    def audio_snapshot(self): return [object()]
    def handle_video(self, frame): pass
    def handle_audio(self, frame): pass


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [None, 'write', 'closing'])
async def test_negotiated_transport_uses_protocol_and_owner_loop(monkeypatch, failure):
    owner = threading.get_ident()
    raw = Mock()
    raw.is_closing.return_value = failure == 'closing'
    calls = []
    def write(*args):
        calls.append(threading.get_ident())
        if failure == 'write':
            raise OSError('synthetic-private-address')
    raw.sendto.side_effect = write
    session = Session('192.0.2.1', {}, loop=asyncio.get_running_loop())
    borrowed = _MediaTransport(raw)
    monkeypatch.setattr(RPStream, '_send_init', lambda self: None)
    monkeypatch.setattr(RPStream, '_disconnect', lambda self: None)
    executor = session._thread_executor
    try:
        await session.start_negotiated_stream(borrowed, ('192.0.2.1', 9296), None, b'id', host_type='PS5')
        protocol = session.stream._protocol
        assert isinstance(protocol, RPStream.Protocol)
        if failure:
            with pytest.raises(ConnectionError):
                await asyncio.to_thread(protocol.sendto, b'data', ('192.0.2.1', 9296))
            await asyncio.sleep(0)
            assert session.is_stopped
        else:
            await asyncio.to_thread(protocol.sendto, b'data', ('192.0.2.1', 9296))
            assert calls == [owner]  # envio concluído, sem segundo callback pendente
        assert 'synthetic-private-address' not in session.error
    finally:
        session.stop()
        await asyncio.to_thread(executor.shutdown, wait=True)
    assert borrowed.is_closing()
    raw.close.assert_not_called()  # o contexto STUN continua dono do socket


@pytest.mark.parametrize('failure', ['pause', 'stale', 'stopped', 'latched', 'task'])
def test_psn_pad_and_cached_frame_obey_connection_checks(monkeypatch, failure):
    from consoleagent import links, media
    monkeypatch.setattr(links, '_luma', lambda frame: None)
    monkeypatch.setattr(media, 'frame_from_luma', lambda *a: media.Frame(True, 'live'))
    link = PsnLink()
    link._session = NS(is_stopped=failure == 'stopped')
    link._controller = Mock()
    link.receiver = NS(last_video_at=time.monotonic() - (11 if failure == 'stale' else 3 if failure == 'pause' else 0),
                       latest_video=NS(width=1280,height=720))
    if failure == 'latched':
        link._connection_error = 'synthetic failure'
    if failure == 'task':
        link._connection = NS(done=lambda: True)
    pad = link.new_pad()
    with pytest.raises(LinkError):
        pad.press('cross')
    link._controller.button.assert_not_called()
    if failure == 'pause':
        assert link.running and link.frame().ok
        pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
        link._controller.button.assert_called_once_with('CROSS', 'press')
    else:
        assert not link.running and not link.frame().ok
        with pytest.raises(LinkError):
            pad.apply({'type': 'axis', 'name': 'right_x', 'value': .5})
        link.receiver.last_video_at = time.monotonic()
        if failure == 'stale':
            assert not link.running  # só reabertura pode limpar a falha fatal


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['closing', 'receive'])
async def test_receive_loss_after_ready_stops_psn_session(monkeypatch, failure):
    raw = Mock()
    raw.is_closing.return_value = False
    class Udp:
        transport = raw
        async def receive_peer_packet(self):
            if failure == 'receive':
                raise OSError('synthetic-private-address')
            await asyncio.Future()
    monkeypatch.setattr('remoteplay.psn.media.control_probe_responder', lambda *a: None)
    monkeypatch.setattr(RPStream, '_send_init', lambda self: None)
    monkeypatch.setattr(RPStream, '_disconnect', lambda self: None)
    receiver = ReadyReceiver()
    # Sessão real, sem decodificador/rede: o receiver sintético serve apenas ao portão de prontidão.
    monkeypatch.setattr(RPStream, 'add_receiver', lambda *a: None)
    async with open_ps4_media(Udp(), {'addr':'192.0.2.1','port':9296}, {}, {}, None, b'id', receiver,
                              platform='PS5') as session:
        raw.is_closing.return_value = failure == 'closing'
        await asyncio.sleep(.35)
        assert session.is_stopped
        assert 'synthetic-private-address' not in session.error
    raw.close.assert_not_called()


@pytest.mark.asyncio
async def test_psn_cleanup_drains_executor_on_owner_loop(monkeypatch):
    monkeypatch.setattr('remoteplay.psn.media.control_probe_responder', lambda *a: None)
    monkeypatch.setattr(RPStream, '_send_init', lambda self: None)
    monkeypatch.setattr(RPStream, '_disconnect', lambda self: None)
    monkeypatch.setattr(RPStream, 'add_receiver', lambda *a: None)
    raw = Mock()
    raw.is_closing.return_value = False
    class Udp:
        transport = raw
        async def receive_peer_packet(self): await asyncio.Future()
    receiver = ReadyReceiver()
    release, entered = threading.Event(), threading.Event()
    def worker():
        entered.set()
        assert release.wait(2)
    pending = None
    try:
        async with open_ps4_media(Udp(), {'addr':'192.0.2.1','port':9296}, {}, {}, None, b'id', receiver,
                                  platform='PS5') as session:
            executor = session._thread_executor
            pending = executor.submit(worker)
            assert entered.wait(1)
            asyncio.get_running_loop().call_later(.15, release.set)
        assert pending.done()
        pending.result()
    finally:
        release.set()
        if pending:
            await asyncio.to_thread(executor.shutdown, wait=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['stopped', 'stale', 'during_confirmation'])
async def test_bench_does_not_send_after_connection_loss(monkeypatch, failure):
    from contextlib import asynccontextmanager
    from consoleagent import ps5_psn_bench as bench
    from consoleagent.config import AgentConfig
    cfg = AgentConfig('offline', 'synthetic', 'synthetic', ps5_psn_native_enabled=True,
                      consoles={'bench': {'platform':'PS5','psn_device_uid':'ab'*32,'psn_account_id':'record'}})
    target = bench.bench_target(cfg, 'bench')
    controller = Mock()
    receiver = NS(last_video_at=time.monotonic() - (3 if failure == 'stale' else 0), close=Mock())
    session = NS(is_stopped=failure == 'stopped')
    closed = []
    @asynccontextmanager
    async def connect(*a, **kw):
        try: yield session
        finally: closed.append(True)
    monkeypatch.setattr('remoteplay.psn.accounts.shared_store', lambda *a: object())
    monkeypatch.setattr('remoteplay.psn.native.open_authorized_connection', connect)
    monkeypatch.setattr('pyremoteplay.controller.Controller', lambda *a: controller)
    monkeypatch.setattr('consoleagent.links._rp', lambda: (None,None,None))
    monkeypatch.setattr('consoleagent.links._make_receiver', lambda *a: receiver)
    asks = []
    async def ask(message):
        asks.append(message)
        if len(asks) > 1:
            session.is_stopped = True
            await asyncio.sleep(.02)
        return True
    with pytest.raises(ConnectionError):
        await bench.run(cfg, target, bench.Report(), ask=ask)
    presses = [c for c in controller.button.call_args_list if c.args == ('PS','press')]
    assert len(presses) == (1 if failure == 'during_confirmation' else 0)
    assert closed == [True]
    controller.stop.assert_called_once()
    receiver.close.assert_called_once()
