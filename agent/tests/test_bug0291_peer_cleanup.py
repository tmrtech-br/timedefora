"""Fechamento offline: falhas terminais e retry limitado, sem hardware."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from consoleagent.webrtc import WebRtcHub


@pytest.fixture
def deadline(monkeypatch):
    original = asyncio.wait_for

    async def short(awaitable, timeout):
        return await original(awaitable, .01 if timeout == 5 else .08 if timeout == 20 else timeout)

    monkeypatch.setattr(asyncio, 'wait_for', short)


@pytest.mark.asyncio
async def test_control_failure_retries_real_stop_then_succeeds():
    hub = WebRtcHub()
    control = Mock(stop=AsyncMock(side_effect=[OSError('transiente'), None]))
    entry = dict(session_id='s', pc=Mock(close=AsyncMock()), video=None, audio=None, control=control)
    hub.peers['c'] = entry
    with pytest.raises(OSError):
        await hub.confirm_closed('c')
    await hub.confirm_closed('c')
    assert control.stop.await_count == 2
    assert not hub.peers and not hub._closing


@pytest.mark.asyncio
async def test_control_failure_stops_at_explicit_terminal_state():
    hub = WebRtcHub()
    control = Mock(stop=AsyncMock(side_effect=OSError('persistente')))
    pc = Mock(close=AsyncMock())
    entry = dict(session_id='s', pc=pc, video=None, audio=None, control=control)
    hub.peers['c'] = entry
    for _ in range(3):
        with pytest.raises(OSError):
            await hub.confirm_closed('c')
    for _ in range(2):
        with pytest.raises(RuntimeError, match='controle.*terminal'):
            await hub.confirm_closed('c')
    assert control.stop.await_count == 3
    assert entry['control_stop_terminal'] is True
    assert hub.peers['c'] is entry
    pc.close.assert_not_called()


@pytest.mark.asyncio
async def test_disposal_failure_is_terminal_without_repeating_partial_ice_stop(deadline):
    hub = WebRtcHub()
    released = asyncio.Event()
    ice = Mock(stop=AsyncMock(side_effect=OSError('parcial')))
    transport = Mock(stop=AsyncMock(), transport=ice)
    pc = Mock(close=AsyncMock(side_effect=released.wait), sctp=None)
    pc.getTransceivers.return_value = [SimpleNamespace(
        sender=SimpleNamespace(transport=transport), receiver=SimpleNamespace(transport=transport))]
    entry = dict(session_id='s', pc=pc, video=None, audio=None)
    hub.peers['c'] = entry
    try:
        with pytest.raises(RuntimeError, match='Falha ao descartar'):
            await hub.confirm_closed('c')
        for _ in range(2):
            with pytest.raises(RuntimeError, match='descarte.*terminal'):
                await hub.confirm_closed('c')
        assert entry['transport_disposal_terminal'] is True
        assert entry in hub._closing['c']
        assert not entry['peer_close_task'].done()
        ice.stop.assert_awaited_once()
        pc.close.assert_awaited_once()
    finally:
        released.set()
        await entry['peer_close_task']
        await asyncio.gather(entry['closing_task'], return_exceptions=True)


@pytest.mark.asyncio
async def test_successful_disposal_keeps_peer_and_lease_until_original_close_finishes(deadline):
    hub = WebRtcHub()
    released = asyncio.Event()
    transport = Mock(stop=AsyncMock(), transport=Mock(stop=AsyncMock()))
    pc = Mock(close=AsyncMock(side_effect=released.wait), sctp=None)
    pc.getTransceivers.return_value = [SimpleNamespace(
        sender=SimpleNamespace(transport=transport), receiver=SimpleNamespace(transport=transport))]
    lease = Mock()
    entry = dict(session_id='s', pc=pc, video=None, audio=None, resource_lease=lease)
    hub.peers['c'] = entry
    try:
        with pytest.raises(TimeoutError):
            await hub.confirm_closed('c')
        assert entry in hub._closing['c']
        original = entry['peer_close_task']
        assert not original.done()
        lease.release.assert_not_called()
        with pytest.raises(TimeoutError):
            await hub.confirm_closed('c')
        assert entry['peer_close_task'] is original and not original.cancelled()
    finally:
        released.set()
        await hub.confirm_closed('c')
    assert not hub._closing
    lease.release.assert_called_once()
    pc.close.assert_awaited_once()
    transport.stop.assert_awaited_once()
