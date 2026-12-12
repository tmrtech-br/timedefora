"""PCM e relógio locais: sem captura física ou rede."""
import asyncio
import json
import sys
from types import SimpleNamespace

import av
import numpy as np
import pytest

from consoleagent import links, webrtc


def pcm(samples=960, value=1, rate=48000):
    frame = av.AudioFrame.from_ndarray(np.full((1, samples * 2), value, dtype=np.int16),
                                       format='s16', layout='stereo')
    frame.sample_rate = rate
    return frame


class Clock:
    now = 100.0
    oversleep = 0

    async def sleep(self, delay):
        self.now += delay + self.oversleep
        self.oversleep = 0


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(links.time, 'monotonic', lambda: clock.now)
    monkeypatch.setattr(asyncio, 'sleep', clock.sleep)
    return clock


@pytest.mark.parametrize('samples,rate', [(240, 48000), (960, 48000), (480, 24000), (4800, 48000)])
def test_receiver_bounds_duration_and_preserves_monitor(samples, rate):
    receiver = links._make_receiver(object)
    frames = [pcm(samples, i, rate) for i in range(50)]
    for frame in frames:
        receiver.handle_audio(frame)
    queued = []
    while (frame := receiver.pop_audio()) is not None:
        queued.append(frame)
    # Teto de rajada; o alvo baixo e exercitado apos consumo em test_audio_bursts.
    assert sum(f.samples / f.sample_rate for f in queued) == pytest.approx(.120)
    assert queued[-1].to_ndarray()[0, -1] == 49
    assert receiver.audio_snapshot() == frames


def test_receiver_normal_pcm_is_contiguous(clock):
    receiver = links._make_receiver(object)
    track = links.make_receiver_audio_track(SimpleNamespace(receiver=receiver))

    async def run():
        for i in range(12):
            receiver.handle_audio(pcm(480, 2 * i + 1))
            receiver.handle_audio(pcm(480, 2 * i + 2))
            frame = await track.recv()
            assert np.all(frame.to_ndarray()[0, :960] == 2 * i + 1)
            assert np.all(frame.to_ndarray()[0, 960:] == 2 * i + 2)
            assert frame.pts == i * 960
    asyncio.run(run())


@pytest.mark.parametrize('during_sleep', [False, True])
def test_receiver_pause_advances_deadline_and_pts(clock, during_sleep):
    track = links.make_receiver_audio_track(SimpleNamespace(receiver=None))

    async def run():
        first = await track.recv()
        if during_sleep:
            clock.oversleep = .205
        else:
            clock.now += .205
        resumed = await track.recv()
        resumed_at = clock.now
        following = await track.recv()
        assert resumed.pts - first.pts >= 10 * 960
        # Retoma a cadência original sem despejar os intervalos perdidos.
        assert clock.now - resumed_at == pytest.approx(.015)
        assert following.pts == resumed.pts + 960
    asyncio.run(run())


def test_receiver_replacement_discards_partial_pcm(clock):
    old, new = links._make_receiver(object), links._make_receiver(object)
    link = SimpleNamespace(receiver=old)
    track = links.make_receiver_audio_track(link)

    async def run():
        old.handle_audio(pcm(1440, 111))
        await track.recv()
        link.receiver = None
        assert not np.any((await track.recv()).to_ndarray())
        link.receiver = new
        new.handle_audio(pcm(960, 222))
        assert np.all((await track.recv()).to_ndarray() == 222)
    asyncio.run(run())


def test_loopback_bounds_queue_and_does_not_burst(monkeypatch, clock):
    monkeypatch.setitem(sys.modules, 'soundcard', SimpleNamespace())
    with monkeypatch.context() as patch:
        patch.setattr(webrtc.threading.Thread, 'start', lambda self: None)
        track = webrtc.make_audio_track(allow_global_loopback=True)

    class Recorder:
        n = 0
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def record(self, numframes):
            self.n += 1
            if self.n == 50:
                track._run = False
            return np.full((numframes, 2), self.n / 100, dtype=np.float32)

    recorder = Recorder()
    sc = sys.modules['soundcard']
    sc.default_speaker = lambda: SimpleNamespace(name='fake')
    sc.get_microphone = lambda **kw: SimpleNamespace(recorder=lambda **kw: recorder)
    monkeypatch.setattr(webrtc.winutil, 'IS_WIN', False)
    track._reader()
    assert track._q.qsize() <= 2

    async def run():
        first = await track.recv()
        clock.now += .205
        second = await track.recv()
        assert second.pts - first.pts >= 10 * 960
        assert second.to_ndarray().max() > first.to_ndarray().max()
    asyncio.run(run())


def test_audio_metrics_trace(monkeypatch, clock, caplog):
    monkeypatch.setenv('CONTROL_TRACE_ENABLED', 'true')
    receiver = links._make_receiver(object)
    for _ in range(10):
        receiver.handle_audio(pcm())
    track = links.make_receiver_audio_track(SimpleNamespace(receiver=receiver))

    async def run():
        await track.recv()
        clock.now += 10
        with caplog.at_level('INFO', logger='consoleagent.media_telemetry'):
            await track.recv()
            await track.recv()
    asyncio.run(run())
    rows = [r.message for r in caplog.records if r.name == 'consoleagent.media_telemetry']
    assert len(rows) == 1
    row = json.loads(rows[0].split(' ', 1)[1])
    # 80 ms no teto inicial + 60 ms de excesso sustentado apos a pausa.
    assert row['audio_descartado_ms'] == pytest.approx(140)
    assert row['audio_pendente_max_ms'] == pytest.approx(120)
    assert row['audio_intervalos_pulados'] >= 499


def test_partial_pcm_is_discarded_after_pause(clock):
    receiver = links._make_receiver(object)
    track = links.make_receiver_audio_track(SimpleNamespace(receiver=receiver))

    async def run():
        receiver.handle_audio(pcm(480, 111))
        assert not np.any((await track.recv()).to_ndarray())
        clock.now += .205
        receiver.handle_audio(pcm(960, 222))
        assert np.all((await track.recv()).to_ndarray() == 222)
    asyncio.run(run())


def test_long_pcm_is_split_without_gaps(clock):
    receiver = links._make_receiver(object)
    data = np.arange(3840, dtype=np.int16).reshape(1, -1)
    frame = av.AudioFrame.from_ndarray(data, format='s16', layout='stereo')
    frame.sample_rate = 48000
    receiver.handle_audio(frame)
    track = links.make_receiver_audio_track(SimpleNamespace(receiver=receiver))

    async def run():
        first, second = await track.recv(), await track.recv()
        assert np.array_equal(np.concatenate([first.to_ndarray(), second.to_ndarray()], axis=1), data)
        assert receiver.audio_snapshot() == [frame]
    asyncio.run(run())


def test_audio_peak_uses_monitor_after_playback(monkeypatch, clock):
    receiver = links._make_receiver(object)
    receiver.handle_audio(pcm(value=16384))
    receiver.pop_audio()
    monkeypatch.setattr(links.time, 'sleep', lambda seconds: setattr(clock, 'now', clock.now + seconds))
    peak, message = links.DirectLink.audio_peak(SimpleNamespace(receiver=receiver), .15)
    assert peak == .5
    assert 'pico 0.5' in message


def test_audio_guard_revokes_pending_receive(clock, monkeypatch):
    from aiortc.mediastreams import MediaStreamError
    allowed = [True]
    track = links.make_receiver_audio_track(SimpleNamespace(receiver=None))
    webrtc.guard_track(track, lambda: allowed[0])

    async def revoke(delay):
        await clock.sleep(delay)
        allowed[0] = False
    monkeypatch.setattr(asyncio, 'sleep', revoke)

    async def run():
        with pytest.raises(MediaStreamError):
            await track.recv()
        allowed[0] = True
        with pytest.raises(MediaStreamError):
            await track.recv()
    asyncio.run(run())


@pytest.mark.parametrize('enabled', [True, False])
def test_audio_metrics_reset_and_opt_in(monkeypatch, clock, caplog, enabled):
    from consoleagent.media_telemetry import AudioTelemetry
    monkeypatch.setenv('CONTROL_TRACE_ENABLED', str(enabled).lower())
    metrics = AudioTelemetry()
    with caplog.at_level('INFO', logger='consoleagent.media_telemetry'):
        metrics.record(discarded=.1, pending=.04, skipped=2)
        clock.now += 10
        metrics.record()
        clock.now += 10
        metrics.record()
    rows = [json.loads(r.message.split(' ', 1)[1]) for r in caplog.records
            if r.name == 'consoleagent.media_telemetry']
    if enabled:
        assert rows == [dict(audio_descartado_ms=100, audio_pendente_max_ms=40, audio_intervalos_pulados=2),
                        dict(audio_descartado_ms=0, audio_pendente_max_ms=0, audio_intervalos_pulados=0)]
    else:
        assert not rows
