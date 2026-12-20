import asyncio
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, Mock

import pytest

from consoleagent.video_encoder import FallbackSlots, HardwareH264, PresetH264
from consoleagent.webrtc import WebRtcHub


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
        encoder.reset()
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
    encoder.reset()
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
async def test_failed_peer_close_is_not_repeated():
    hub = WebRtcHub()
    pc = Mock(close=AsyncMock(side_effect=OSError('falha')))
    hub.peers['c'] = dict(session_id='s', pc=pc, video=None, audio=None)
    with pytest.raises(OSError):
        await hub.confirm_closed('c')
    for _ in range(3):
        with pytest.raises(RuntimeError):
            await hub.confirm_closed('c')
    pc.close.assert_awaited_once()
    assert hub._closing['c']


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
    encoder.reset()
    assert slots.used == 0
    pc.close.assert_awaited_once()
