import asyncio
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, Mock

import pytest

from consoleagent.video_encoder import FallbackSlots, HardwareH264, PresetH264
from consoleagent.webrtc import WebRtcHub


def test_slot_is_retained_during_encoder_recreation(monkeypatch):
    slots = FallbackSlots(1)
    first = HardwareH264(4000, 'veryfast', 'nvenc')
    first.fallback_slots = slots
    first.hardware = None
    first._software_fallback = True
    monkeypatch.setattr(PresetH264, '_open', lambda *args: object())
    first.codec = first._open(None, 1000)
    first.reset()
    with pytest.raises(RuntimeError, match='Capacidade'):
        slots.acquire()
    first.codec = first._open(None, 1000)
    assert slots.used == 1
    first.close_fallback()
    assert slots.used == 0


def test_fallback_pressure_and_open_failure(monkeypatch, caplog):
    slots = FallbackSlots(2)
    encoders = [HardwareH264(4000, 'veryfast', 'nvenc') for _ in range(3)]
    for encoder in encoders:
        encoder.fallback_slots = slots
        encoder.hardware = None
        encoder._software_fallback = True
    monkeypatch.setattr(PresetH264, '_open', lambda *args: object())
    def open_one(encoder):
        try:
            encoder.codec = encoder._open(None, 1000)
            return True
        except RuntimeError:
            return False
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert sum(pool.map(open_one, encoders)) == 2
    assert slots.used == 2
    assert 'limite de encoders' in caplog.text
    for encoder in encoders:
        encoder.close_fallback()
    assert slots.used == 0
    def fail(*args):
        raise ValueError('falha controlada')
    monkeypatch.setattr(PresetH264, '_open', fail)
    with pytest.raises(ValueError):
        encoders[0]._open(None, 1000)
    assert slots.used == 0


def test_hardware_failure_reserves_before_software_open(monkeypatch):
    slots = FallbackSlots(1)
    encoder = HardwareH264(4000, 'veryfast', 'nvenc')
    encoder.fallback_slots = slots
    def encode(self, frame, force):
        if self.hardware:
            raise ValueError('falha de hardware')
        self.codec = self._open(frame, 1000)
        yield b'frame'
    monkeypatch.setattr(PresetH264, '_encode_frame', encode)
    monkeypatch.setattr(PresetH264, '_open', lambda *args: object())
    from types import SimpleNamespace
    frame = SimpleNamespace(width=1280, height=720)
    assert list(encoder._encode_frame(frame, False)) == [b'frame']
    assert slots.used == 1
    other = HardwareH264(4000, 'veryfast', 'nvenc')
    other.fallback_slots = slots
    with pytest.raises(RuntimeError, match='Capacidade de fallback'):
        list(other._encode_frame(frame, False))
    encoder.close_fallback()
    assert slots.used == 0


def test_fallback_encode_failure_releases_open_context(monkeypatch):
    slots = FallbackSlots(1)
    encoder = HardwareH264(4000, 'veryfast', 'nvenc')
    encoder.fallback_slots = slots
    def encode(self, frame, force):
        if self.hardware:
            raise ValueError('hardware')
        self.codec = self._open(frame, 1000)
        raise RuntimeError('falha após abertura')
        yield
    monkeypatch.setattr(PresetH264, '_encode_frame', encode)
    monkeypatch.setattr(PresetH264, '_open', lambda *args: object())
    from types import SimpleNamespace
    with pytest.raises(RuntimeError, match='falha após abertura'):
        list(encoder._encode_frame(SimpleNamespace(width=1, height=1), False))
    assert slots.used == 0
    assert encoder.codec is None


@pytest.mark.asyncio
async def test_peer_close_retries_only_after_failure():
    hub = WebRtcHub()
    gate = asyncio.Event()
    async def close():
        await gate.wait()
        raise OSError('falha')
    pc = Mock(close=AsyncMock(side_effect=close))
    hub.peers['c'] = dict(session_id='s', pc=pc, video=None, audio=None)
    await hub.close('c')
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert pc.close.await_count == 1
    gate.set()
    with pytest.raises(OSError):
        await hub.confirm_closed('c')
    with pytest.raises(OSError):
        await hub.confirm_closed('c')
    assert pc.close.await_count == 2
    assert hub._closing['c']


@pytest.mark.asyncio
async def test_completed_successful_close_is_not_called_again():
    hub = WebRtcHub()
    pc = Mock(close=AsyncMock())
    previous = asyncio.create_task(pc.close())
    await previous
    entry = dict(session_id='s', pc=pc, video=None, audio=None, peer_close_task=previous)
    hub._closing['c'] = [entry]
    await hub._close_peer('c', entry)
    pc.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_pending_peer_keeps_encoder_slot_until_encoder_reset(monkeypatch):
    slots = FallbackSlots(1)
    encoder = HardwareH264(4000, 'veryfast', 'nvenc')
    encoder.fallback_slots = slots
    encoder.hardware = None
    encoder._software_fallback = True
    monkeypatch.setattr(PresetH264, '_open', lambda *args: object())
    encoder.codec = encoder._open(None, 1000)
    gate = asyncio.Event()
    pc = Mock(close=AsyncMock(side_effect=gate.wait))
    hub = WebRtcHub()
    hub.peers['c'] = dict(session_id='s', pc=pc, video=None, audio=None)
    await hub.close('c')
    await asyncio.sleep(0)
    assert slots.used == 1
    with pytest.raises(RuntimeError):
        slots.acquire()
    gate.set()
    await hub._closing['c'][0]['closing_task']
    assert slots.used == 1  # a referência ao encoder ainda está viva
    encoder.close_fallback()
    assert slots.used == 0
    pc.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_close_disposes_real_transport_and_stops_sender(monkeypatch):
    from aiortc import RTCPeerConnection
    pc = RTCPeerConnection()
    transceiver = pc.addTransceiver('video')
    sender = transceiver.sender
    sender.stop = AsyncMock(wraps=sender.stop)
    ice = sender.transport.transport
    calls = 0
    gate = asyncio.Event()
    async def failing_close():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError('falha controlada')
        await gate.wait()
    pc.close = failing_close
    original_wait = asyncio.wait_for
    async def short_wait(awaitable, timeout):
        return await original_wait(awaitable, .02 if timeout == 5 else timeout)
    monkeypatch.setattr(asyncio, 'wait_for', short_wait)
    hub = WebRtcHub()
    hub.peers['c'] = dict(session_id='s', pc=pc, video=None, audio=None)
    await hub.close('c')
    with pytest.raises(OSError):
        await hub.confirm_closed('c')
    task = asyncio.create_task(hub.confirm_closed('c'))
    try:
        for _ in range(100):
            if ice.state == 'closed' and sender.stop.await_count:
                break
            await asyncio.sleep(.005)
        assert ice.state == 'closed'
        sender.stop.assert_awaited_once()
        assert calls == 2 and not task.done()
    finally:
        gate.set()
        await task
