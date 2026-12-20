import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from consoleagent.video_encoder import FallbackSlots, HardwareH264, PresetH264, FallbackCapacityError
from consoleagent.webrtc import notify_fallback_capacity, acknowledge_fallback_capacity


def test_encoder_reports_only_exhausted_fallback_from_worker(monkeypatch):
    slots = FallbackSlots(1)
    slots.acquire()
    encoder = HardwareH264(4000, 'veryfast', 'nvenc')
    encoder.fallback_slots = slots
    notices = []
    encoder.on_fallback_capacity = lambda: notices.append('capacity')
    def encode(self, frame, force):
        if self.hardware:
            raise ValueError('hardware')
        self._open(frame, 1000)
        yield b'frame'
    monkeypatch.setattr(PresetH264, '_encode_frame', encode)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(lambda: list(encoder._encode_frame(SimpleNamespace(width=1, height=1), False)))
        with pytest.raises(FallbackCapacityError):
            future.result()
    assert notices == ['capacity']
    slots.release()


@pytest.mark.asyncio
async def test_capacity_waits_for_channel_and_ack_before_existing_close():
    channel = SimpleNamespace(readyState='connecting', send=lambda data: sent.append(data))
    sent = []
    entry = {'control_channel': channel, 'capacity_ack': asyncio.Event()}
    close = AsyncMock()
    current = lambda: True
    task = asyncio.create_task(notify_fallback_capacity(entry, current, close, timeout=1, interval=0.01))
    await asyncio.sleep(0.03)
    assert not sent and not close.await_count
    channel.readyState = 'open'
    await asyncio.sleep(0.03)
    assert any('capacidade_esgotada' in payload for payload in sent)
    entry['capacity_ack'].set()
    await task
    close.assert_awaited_once()


@pytest.mark.asyncio
async def test_capacity_does_not_close_replacement_and_times_out():
    entry = {'capacity_ack': asyncio.Event()}
    close = AsyncMock()
    await notify_fallback_capacity(entry, lambda: False, close, timeout=0.02, interval=0.01)
    close.assert_not_awaited()
    await notify_fallback_capacity(entry, lambda: True, close, timeout=0.02, interval=0.01)
    close.assert_awaited_once()

def test_other_encoder_errors_do_not_report_capacity(monkeypatch):
    encoder = HardwareH264(4000, 'veryfast', 'nvenc')
    encoder.fallback_slots = FallbackSlots(1)
    notices = []
    encoder.on_fallback_capacity = lambda: notices.append('capacity')
    encoder.hardware = None
    encoder._software_fallback = True
    def fail(*args):
        raise ValueError('other failure')
    monkeypatch.setattr(PresetH264, '_open', fail)
    with pytest.raises(ValueError):
        encoder._open(None, 1000)
    assert notices == []
    assert encoder.fallback_slots.used == 0


@pytest.mark.asyncio
async def test_early_ack_is_ignored_until_notice_is_sent():
    entry = {'capacity_ack': asyncio.Event()}
    close = AsyncMock()
    acknowledge_fallback_capacity(entry)
    assert not entry['capacity_ack'].is_set()
    sent = []
    entry['control_channel'] = SimpleNamespace(readyState='open', send=sent.append)
    task = asyncio.create_task(notify_fallback_capacity(entry, lambda: True, close, timeout=1, interval=0.01))
    await asyncio.sleep(0.03)
    assert sent and not close.await_count
    acknowledge_fallback_capacity(entry)
    await task
    close.assert_awaited_once()
