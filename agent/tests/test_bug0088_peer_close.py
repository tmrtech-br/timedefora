"""Regressão de fechamento com aiortc instalado, sem console ou rede."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from aiortc import RTCConfiguration, RTCPeerConnection

from consoleagent.webrtc import WebRtcHub


@pytest.fixture
def short_close_timeout(monkeypatch):
    wait_for = asyncio.wait_for

    async def shortened(awaitable, timeout):
        return await wait_for(awaitable, .02 if timeout == 5 else .1 if timeout == 20 else timeout)

    monkeypatch.setattr(asyncio, 'wait_for', shortened)


def stalled_peer():
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    transceiver = pc.addTransceiver('video')
    blocked = asyncio.Event()
    transceiver.stop_gate = blocked
    transceiver.stop = AsyncMock(side_effect=blocked.wait)
    # O ICE real deve fechar seus protocolos; nenhum socket é aberto.
    ice = transceiver.receiver.transport.transport
    protocol = Mock(close=AsyncMock())
    ice._connection._protocols.append(protocol)
    return pc, transceiver, ice, protocol


@pytest.mark.asyncio
async def test_installed_aiortc_close_future_is_poisoned_by_retry_timeout():
    pc, transceiver, ice, protocol = stalled_peer()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(pc.close(), .01)
    closed = pc._RTCPeerConnection__isClosed
    assert not closed.done()  # Primeiro timeout interrompe antes de set_result.
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(pc.close(), .01)
    assert closed.cancelled()
    with pytest.raises(asyncio.CancelledError):
        await pc.close()
    await transceiver.receiver.transport.stop()
    await ice.stop()
    protocol.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_timeout_disposes_transports_and_allows_next_cleanup(short_close_timeout):
    hub = WebRtcHub()
    pc, transceiver, ice, protocol = stalled_peer()
    pc.createDataChannel('locaplay-controls')
    control_ice = pc.sctp.transport.transport
    control_protocol = Mock(close=AsyncMock())
    control_ice._connection._protocols.append(control_protocol)
    video, audio = Mock(), Mock()
    control = Mock(stop=AsyncMock())
    entry = dict(session_id='old', pc=pc, video=video, audio=audio, control=control)
    hub.peers['c'] = entry
    try:
        with pytest.raises(TimeoutError):
            await hub.confirm_closed('c', 'old')
        assert entry in hub._closing['c']
        assert not entry['peer_close_task'].done()
        assert not pc._RTCPeerConnection__isClosed.done()
    finally:
        transceiver.stop_gate.set()
        await hub.confirm_closed('c', 'old')
    assert not hub.peers and not hub._closing
    video.stop.assert_called_once()
    audio.stop.assert_called_once()
    control.stop.assert_awaited_once()
    protocol.close.assert_awaited_once()
    control_protocol.close.assert_awaited_once()
    assert ice.state == 'closed' and not ice._connection._protocols
    assert ice._connection._closed
    successor = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    hub.peers['c'] = dict(session_id='new', pc=successor, video=None, audio=None)
    await hub.confirm_closed('c', 'old')
    assert hub.peers['c']['pc'] is successor
    await hub.confirm_closed('c', 'new')
    assert not hub._closing


@pytest.mark.asyncio
async def test_disposal_timeout_keeps_same_ice_cleanup_until_it_finishes(short_close_timeout):
    hub = WebRtcHub()
    pc, transceiver, ice, protocol = stalled_peer()
    released = asyncio.Event()
    protocol.close.side_effect = released.wait
    entry = dict(session_id='old', pc=pc, video=None, audio=None)
    hub.peers['c'] = entry
    try:
        with pytest.raises(TimeoutError):
            await hub.confirm_closed('c')
        assert entry in hub._closing['c']
        assert ice.state == 'closed' and not ice._connection._closed
        assert not entry['transport_disposal'].done()
        assert not entry['peer_close_task'].done()
        assert not pc._RTCPeerConnection__isClosed.done()
    finally:
        released.set()
        transceiver.stop_gate.set()
        await hub.confirm_closed('c')
    protocol.close.assert_awaited_once()
    assert ice._connection._closed and not hub._closing


@pytest.mark.asyncio
async def test_failed_transport_disposal_never_confirms_cleanup(short_close_timeout):
    hub = WebRtcHub()
    pc, transceiver, ice, protocol = stalled_peer()
    protocol.close.side_effect = OSError('falha simulada')
    entry = dict(session_id='old', pc=pc, video=None, audio=None)
    hub.peers['c'] = entry
    try:
        with pytest.raises(RuntimeError, match='Falha ao descartar'):
            await hub.confirm_closed('c')
        with pytest.raises(RuntimeError, match='descarte.*terminal'):
            await hub.confirm_closed('c')
        assert entry in hub._closing['c']
        assert not ice._connection._closed
        assert entry['transport_disposal_terminal'] is True
        protocol.close.assert_awaited_once()
        assert not entry['peer_close_task'].done()
    finally:
        # Libera somente os objetos sintéticos do teste.
        transceiver.stop_gate.set()
        await asyncio.gather(entry['closing_task'], entry['peer_close_task'], return_exceptions=True)


@pytest.mark.asyncio
async def test_cancelled_confirmation_does_not_cancel_peer_close():
    hub = WebRtcHub()
    entered, released = asyncio.Event(), asyncio.Event()

    async def close():
        entered.set()
        await released.wait()

    entry = dict(session_id='old', pc=Mock(close=close), video=None, audio=None)
    hub.peers['c'] = entry
    confirmation = asyncio.create_task(hub.confirm_closed('c'))
    await entered.wait()
    confirmation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await confirmation
    assert not entry['peer_close_task'].done()
    released.set()
    await hub.confirm_closed('c')
    assert not hub._closing


@pytest.mark.asyncio
async def test_disposal_closes_real_loopback_udp_socket(short_close_timeout):
    from aioice.ice import StunProtocol

    hub = WebRtcHub()
    pc, transceiver, ice, protocol = stalled_peer()
    ice._connection._protocols.clear()
    transport, protocol = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: StunProtocol(ice._connection), local_addr=('127.0.0.1', 0))
    udp_socket = transport.get_extra_info('socket')
    ice._connection._protocols.append(protocol)
    entry = dict(session_id='old', pc=pc, video=None, audio=None)
    hub.peers['c'] = entry
    try:
        assert udp_socket.fileno() != -1
        with pytest.raises(TimeoutError):
            await hub.confirm_closed('c')
        assert entry in hub._closing['c']
        assert not entry['peer_close_task'].done()
        assert transport.is_closing()
        assert udp_socket.fileno() == -1
        assert ice._connection._closed
    finally:
        transceiver.stop_gate.set()
        await hub.confirm_closed('c')
        transport.close()
    assert not hub._closing


@pytest.mark.asyncio
async def test_disposal_never_cancels_original_peer_close(short_close_timeout):
    hub = WebRtcHub()
    pc, transceiver, ice, protocol = stalled_peer()
    released = asyncio.Event()
    transceiver.stop.side_effect = released.wait
    entry = dict(session_id='old', pc=pc, video=None, audio=None)
    hub.peers['c'] = entry
    try:
        with pytest.raises(TimeoutError):
            await hub.confirm_closed('c')
        assert ice._connection._closed
        assert entry in hub._closing['c']
        assert not entry['peer_close_task'].done()
        assert not pc._RTCPeerConnection__isClosed.done()
    finally:
        released.set()
        await hub.confirm_closed('c')
    assert pc._RTCPeerConnection__isClosed.result() is True
    assert not entry['peer_close_task'].cancelled()
    assert not hub._closing


@pytest.mark.asyncio
async def test_blocked_control_stop_has_deadline_and_retry_reuses_task(short_close_timeout):
    hub = WebRtcHub()
    released = asyncio.Event()
    control = Mock(stop=AsyncMock(side_effect=released.wait))
    pc = Mock(close=AsyncMock())
    entry = dict(session_id='old', pc=pc, video=None, audio=None, control=control)
    hub.peers['c'] = entry
    try:
        # A guarda externa apenas impede que a regressão paralise a suíte.
        for _ in range(2):
            confirmation = asyncio.create_task(hub.confirm_closed('c'))
            done, _ = await asyncio.wait([confirmation], timeout=.2)
            if not done:
                confirmation.cancel()
                await asyncio.gather(confirmation, return_exceptions=True)
            assert done, 'fechamento do controle sem prazo'
            with pytest.raises(TimeoutError):
                await confirmation
            assert hub.peers.get('c') is entry or entry in hub._closing.get('c', [])
            assert not entry['control_stop_task'].done()
        control.stop.assert_awaited_once()
        pc.close.assert_not_called()
    finally:
        released.set()
        await hub.confirm_closed('c')
    assert not hub._closing
    control.stop.assert_awaited_once()
    pc.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_concurrent_control_cleanup_closes_peer_only_once():
    hub = WebRtcHub()
    entered, released = asyncio.Event(), asyncio.Event()

    async def stop_control():
        entered.set()
        await released.wait()

    control = Mock(stop=AsyncMock(side_effect=stop_control))
    pc, video = Mock(close=AsyncMock()), Mock()
    hub.peers['c'] = dict(session_id='old', pc=pc, video=video, audio=None, control=control)
    first = asyncio.create_task(hub.confirm_closed('c'))
    await entered.wait()
    second = asyncio.create_task(hub.confirm_closed('c'))
    await asyncio.sleep(0)
    released.set()
    await asyncio.gather(first, second)
    control.stop.assert_awaited_once()
    pc.close.assert_awaited_once()
    video.stop.assert_called_once()
    assert not hub._closing


@pytest.mark.asyncio
async def test_confirmation_deadline_preserves_same_pending_close(monkeypatch):
    wait_for = asyncio.wait_for

    async def shortened(awaitable, timeout):
        return await wait_for(awaitable, .02 if timeout == 20 else timeout)

    monkeypatch.setattr(asyncio, 'wait_for', shortened)
    hub = WebRtcHub()
    released = asyncio.Event()
    pc = Mock(close=AsyncMock(side_effect=released.wait))
    entry = dict(session_id='old', pc=pc, video=None, audio=None)
    hub.peers['c'] = entry
    try:
        with pytest.raises(TimeoutError):
            await hub.confirm_closed('c')
        closing_task, peer_task = entry['closing_task'], entry['peer_close_task']
        with pytest.raises(TimeoutError):
            await hub.confirm_closed('c')
        assert entry['closing_task'] is closing_task and not closing_task.done()
        assert entry['peer_close_task'] is peer_task and not peer_task.done()
        assert entry in hub._closing['c']
    finally:
        released.set()
        await hub.confirm_closed('c')
    pc.close.assert_awaited_once()
    assert not hub._closing
