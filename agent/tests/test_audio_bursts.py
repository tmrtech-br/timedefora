"""Simulacao offline: produtor independente, timer quantizado e pausa do consumidor."""
import asyncio
import math
from types import SimpleNamespace

import numpy as np
import pytest

from consoleagent import links
from test_audio_latency import pcm


def simulate(monkeypatch, *, burst=True, quantum=.015625, stall=0):
    now = [0.0]
    monkeypatch.setattr(links.time, 'monotonic', lambda: now[0])
    receiver = links._make_receiver(object)
    totals = dict(discarded=0.0, pending=0.0, skipped=0)

    def record(*, discarded=0, pending=0, skipped=0):
        totals['discarded'] += discarded
        totals['pending'] = max(totals['pending'], pending)
        totals['skipped'] += skipped

    receiver._audio_metrics = SimpleNamespace(record=record)
    arrivals = [((i // 24) * .24 + .05 if burst and i % 24 < 6 else i * .01)
                for i in range(1000)]
    produced = 0
    stalled = False

    async def sleep(delay):
        nonlocal produced, stalled
        target = now[0] + delay
        if quantum:
            target = math.ceil((target - 1e-9) / quantum) * quantum
        if stall and not stalled and target >= 5:
            target += stall
            stalled = True
        while produced < len(arrivals) and arrivals[produced] <= target + 1e-9:
            now[0] = arrivals[produced]
            receiver.handle_audio(pcm(480, produced + 1))
            produced += 1
        now[0] = target

    monkeypatch.setattr(asyncio, 'sleep', sleep)
    track = links.make_receiver_audio_track(SimpleNamespace(receiver=receiver))
    played = []
    ages = []
    silence = 0

    async def run():
        nonlocal silence
        while now[0] < 10.2:
            frame = await track.recv()
            values = frame.to_ndarray().reshape(-1, 2)[:, 0]
            played.extend(values[values != 0].tolist())
            ages.extend(now[0] - (int(value) - 1) * .01 for value in values[::480] if value)
            silence += int(np.count_nonzero(values == 0))

    asyncio.run(run())
    totals['silence'] = silence / 48  # ms, inclui inicio/fim sem fonte
    totals['played'] = len(played) / 48
    totals['ordered'] = all(a <= b for a, b in zip(played, played[1:]))
    totals['age_mean_ms'] = round(sum(ages) / len(ages) * 1000, 3)
    totals['age_max_ms'] = round(max(ages) * 1000, 3)
    return totals


@pytest.mark.parametrize('quantum', [0, .001, .015625])
def test_normal_bursts_are_lossless(monkeypatch, quantum):
    result = simulate(monkeypatch, quantum=quantum)
    print('bursts', quantum, result)
    assert result['discarded'] == pytest.approx(0)
    assert result['played'] == 10000
    assert result['ordered']
    assert result['pending'] <= .120001
    assert result['skipped'] == 0


def test_regular_source_needs_no_added_prebuffer(monkeypatch):
    result = simulate(monkeypatch, burst=False, quantum=.015625)
    print('regular', result)
    assert result['discarded'] == 0
    assert result['played'] == 10000
    assert result['age_max_ms'] < 40
    assert result['pending'] <= .040001


@pytest.mark.parametrize('burst', [False, True])
def test_isolated_lease_stall_is_bounded(monkeypatch, burst):
    result = simulate(monkeypatch, burst=burst, stall=.250)
    print('stall', burst, result)
    assert result['pending'] <= .120001
    assert .12 <= result['discarded'] <= .30
    assert 11 <= result['skipped'] <= 13
    assert result['ordered']


def test_sustained_backlog_returns_to_low_target(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(links.time, 'monotonic', lambda: now[0])
    receiver = links._make_receiver(object)
    receiver.handle_audio(pcm(4800))  # 100 ms, sem truncar rajada isolada
    assert receiver._audio_seconds == pytest.approx(.100)
    for tick in range(30):
        now[0] = tick * .020
        receiver.pop_audio(960)
        receiver.record_audio_playback(0)
        receiver.handle_audio(pcm())
    assert receiver._audio_seconds <= .040001


def test_hard_ceiling_includes_partial_and_keeps_newest(monkeypatch):
    receiver = links._make_receiver(object)
    receiver.record_audio_playback(.015)
    receiver.handle_audio(pcm(9600, 7))
    assert receiver._audio_seconds + .015 <= .120001
    assert receiver._audio_seconds == pytest.approx(.105)
    assert receiver.audio_snapshot()[0].samples == 9600
    assert np.all(receiver.pop_audio().to_ndarray() == 7)


def test_hard_ceiling_cuts_exact_oldest_samples():
    import av

    receiver = links._make_receiver(object)
    data = np.arange(2 * 7001, dtype=np.int16).reshape(1, -1)
    frame = av.AudioFrame.from_ndarray(data, format='s16', layout='stereo')
    frame.sample_rate = 48000
    receiver.handle_audio(frame)
    kept = receiver.pop_audio()
    assert kept.samples == 5760
    assert np.array_equal(kept.to_ndarray(), data[:, -11520:])
    assert receiver.audio_snapshot() == [frame]


def test_short_excess_resets_sustained_timer(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(links.time, 'monotonic', lambda: now[0])
    receiver = links._make_receiver(object)
    for start in [0.0, .19, .38]:
        now[0] = start
        receiver.handle_audio(pcm(2880))
        receiver.record_audio_playback(0)
        assert receiver._audio_seconds == pytest.approx(.060)
        receiver.pop_audio(1920)
        now[0] += .02
        receiver.record_audio_playback(0)
        assert receiver._audio_seconds == pytest.approx(.020)
        receiver.pop_audio()


def test_ceiling_counts_pcm_while_track_assembles_block():
    receiver = links._make_receiver(object)
    receiver.handle_audio(pcm(480))
    receiver.pop_audio(960, playback=True)
    receiver.handle_audio(pcm(5760))  # produtor pode chegar entre os pops da trilha
    assert receiver._audio_partial_seconds == pytest.approx(.010)
    assert receiver._audio_seconds + receiver._audio_partial_seconds == pytest.approx(.120)
