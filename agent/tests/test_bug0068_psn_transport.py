"""Contrato PSN/Protocol real, sem rede, console ou credenciais."""
import asyncio
import threading
from types import SimpleNamespace

import pytest

from pyremoteplay.session import Session
from pyremoteplay.stream import RPStream
from remoteplay.psn import media
from remoteplay.psn.play_session import RemotePlaySessionError


PEER = ('127.0.0.1', 9296)


class BorrowedTransport:
    def __init__(self):
        self.closed = False
        self.writes = []
        self.error = None
        self.socket = object()

    def is_closing(self):
        return self.closed

    def get_extra_info(self, name, default=None):
        return self.socket if name == 'socket' else default

    def sendto(self, data, endpoint):
        if self.error:
            raise self.error
        self.writes.append((data, endpoint, threading.get_ident()))

    def close(self):
        self.closed = True


def protocol_for(transport):
    stopped = asyncio.Event()
    session = SimpleNamespace(loop=asyncio.get_running_loop(), error='', stop=stopped.set)
    stream = SimpleNamespace(_session=session, stop_event=stopped)
    protocol = RPStream.Protocol(stream)
    protocol.connection_made(transport)
    return protocol, session, stopped


@pytest.mark.asyncio
@pytest.mark.parametrize('worker', [False, True])
async def test_real_adapter_sends_inline_on_owner_loop(worker):
    raw = BorrowedTransport()
    protocol, _, stopped = protocol_for(media._MediaTransport(raw))
    owner = threading.get_ident()
    if worker:
        await asyncio.to_thread(protocol.sendto, b'packet', PEER)
    else:
        protocol.sendto(b'packet', PEER)
    # Mesmo no loop dono, o envio deve estar concluído ao retornar.
    assert raw.writes == [(b'packet', PEER, owner)]
    assert protocol.socket is raw.socket
    assert protocol.transport.get_extra_info('missing', 'default') == 'default'
    assert not stopped.is_set()
    protocol.close()
    assert protocol.transport.is_closing()
    assert not raw.closed  # O proprietário continua sendo o STUN.


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['adapter_closed', 'socket_closed', 'socket_error', 'missing'])
async def test_real_adapter_failure_reaches_protocol_and_stops_session(failure):
    raw = BorrowedTransport()
    adapter = media._MediaTransport(None if failure == 'missing' else raw)
    protocol, session, stopped = protocol_for(adapter)
    if failure == 'adapter_closed':
        adapter.close()
    elif failure == 'socket_closed':
        raw.close()
    elif failure == 'socket_error':
        raw.error = OSError('synthetic socket error')
    with pytest.raises(ConnectionError) as error:
        await asyncio.to_thread(protocol.sendto, b'packet', PEER)
    if failure == 'socket_error':
        assert error.value.__cause__ is raw.error
    await asyncio.wait_for(stopped.wait(), 1)
    assert 'Queda de conexão' in session.error
    with pytest.raises(ConnectionError):
        protocol.sendto(b'followup', PEER)
    assert raw.writes == []
    protocol.close()
    protocol.close()
    assert adapter.is_closing()


class PeerQueue:
    def __init__(self):
        self.transport = BorrowedTransport()
        self.queue = asyncio.Queue()
        self.waiting = asyncio.Event()

    async def receive_peer_packet(self):
        self.waiting.set()
        item = await self.queue.get()
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def negotiated(monkeypatch):
    sessions = []

    async def start(session, transport, peer, cipher, identifier):
        session._stop_event = asyncio.Event()
        session._state = Session.State.RUNNING
        session._stream = RPStream(session, asyncio.Event())
        session.stream._protocol = RPStream.Protocol(session.stream)
        session.stream._protocol.connection_made(transport)
        session.stream._disconnect = lambda: session.stream._protocol.sendto(b'disconnect', peer)
        session.stream.handle = lambda data: setattr(session.receiver, 'latest_video', data)
        sessions.append(session)

    monkeypatch.setattr(Session, 'start_negotiated_stream', start)
    monkeypatch.setattr(media, 'control_probe_responder', lambda *args: lambda *args: None)
    return sessions


def context(udp, receiver):
    return media.open_ps4_media(udp, {'addr': PEER[0], 'port': PEER[1]}, {}, {},
                               None, b'offline', receiver, timeout=1)


@pytest.mark.asyncio
@pytest.mark.parametrize('arrival', ['early', 'late', 'never'])
async def test_card320_ps4_first_video_wakeup_window(negotiated, monkeypatch, arrival):
    from pyremoteplay.receiver import AVReceiver

    # Relógio acelerado: preserva a relação 10 s + 20 s sem esperar 30 s reais.
    assert media.PS4_MEDIA_TIMEOUT_SECONDS == 30
    assert media.MEDIA_WAKEUP_NOTICE_SECONDS == 10
    monkeypatch.setattr(media, 'PS4_MEDIA_TIMEOUT_SECONDS', .3)
    monkeypatch.setattr(media, 'MEDIA_WAKEUP_NOTICE_SECONDS', .1)
    class Receiver(AVReceiver):
        latest_video = None

    receiver = Receiver()
    udp = PeerQueue()
    notices = []

    async def deliver():
        await asyncio.sleep(.02 if arrival == 'early' else .16)
        udp.queue.put_nowait((b'frame', PEER))

    delivery = asyncio.create_task(deliver()) if arrival != 'never' else None
    ctx = media.open_ps4_media(udp, {'addr': PEER[0], 'port': PEER[1]}, {}, {}, None, b'id',
                               receiver, progress=lambda *args: notices.append(args))
    try:
        if arrival == 'never':
            with pytest.raises(media.MediaNegotiationError, match='Console ligado, sem vídeo'):
                async with ctx:
                    pytest.fail('Sem vídeo não pode conectar')
        else:
            async with ctx:
                assert receiver.latest_video == b'frame'
        assert bool(notices) == (arrival != 'early')
        if notices:
            assert notices[0] == ('media_waiting', 'Console ligado, sem vídeo (aguardando imagem).')
        assert negotiated[0].is_stopped
    finally:
        if delivery:
            await delivery


@pytest.mark.asyncio
@pytest.mark.parametrize('video_ready', [False, True])
@pytest.mark.parametrize('failure', ['closed', 'receive_error'])
async def test_borrowed_socket_loss_stops_media_without_protocol_callback(negotiated, video_ready, failure):
    from pyremoteplay.receiver import AVReceiver

    class Receiver(AVReceiver):
        latest_video = b'frame' if video_ready else None

    udp = PeerQueue()
    receiver = Receiver()
    receiver.latest_video = b'frame' if video_ready else None

    async def lose_socket():
        await udp.waiting.wait()
        if failure == 'closed':
            udp.transport.close()  # Nenhum connection_lost é entregue ao RPStream.
        else:
            udp.queue.put_nowait(OSError('synthetic receive error'))

    loss = asyncio.create_task(lose_socket())
    try:
        if video_ready:
            async with context(udp, receiver) as session:
                async with asyncio.timeout(1):
                    while not session.is_stopped:
                        await asyncio.sleep(.01)
        else:
            with pytest.raises(RemotePlaySessionError, match='Queda de conexão'):
                async with context(udp, receiver):
                    pytest.fail('Não deve abrir mídia sem quadro')
        assert negotiated[0].is_stopped
        assert 'transporte de mídia PSN indisponível' in negotiated[0].error
        assert 'synthetic' not in negotiated[0].error
    finally:
        loss.cancel()
        await asyncio.gather(loss, return_exceptions=True)


@pytest.mark.asyncio
async def test_media_exit_drains_worker_without_blocking_owner_loop(negotiated, monkeypatch):
    from pyremoteplay.receiver import AVReceiver

    class Receiver(AVReceiver):
        latest_video = b'frame'

    udp = PeerQueue()
    receiver = Receiver()
    receiver.latest_video = b'frame'
    queued = threading.Event()
    loop = asyncio.get_running_loop()
    schedule = loop.call_soon_threadsafe

    def intercept(callback, *args, **kwargs):
        handle = schedule(callback, *args, **kwargs)
        if getattr(callback, '__name__', '') == 'invoke':
            queued.set()
        return handle

    monkeypatch.setattr(loop, 'call_soon_threadsafe', intercept)
    async with context(udp, receiver) as session:
        executor = session._thread_executor
        protocol = session.stream._protocol
        pending = executor.submit(protocol.sendto, b'pending', PEER)
        assert queued.wait(1)  # O worker está aguardando o loop dono.
    assert pending.done()
    assert all(not thread.is_alive() for thread in executor._threads)
    assert session.is_stopped and protocol.transport.is_closing()
    assert not udp.transport.closed
    assert any(data == b'disconnect' for data, *_ in udp.transport.writes)
    # O callback pode executar antes ou depois de stop; nunca fica pendurado.
    try:
        pending.result()
    except ConnectionError:
        pass
