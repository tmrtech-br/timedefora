import logging
from types import SimpleNamespace

import pytest


def test_cpu_cache_requires_complete_fresh_window(monkeypatch):
    import psutil
    from consoleagent import webrtc

    class Finished(BaseException):
        pass

    now = [100.0]
    reads = iter((15, 80, 30))
    def sample(interval):
        assert interval == 1.0
        try:
            return next(reads)
        except StopIteration:
            raise Finished()

    monkeypatch.setattr(psutil, 'cpu_percent', sample)
    monkeypatch.setattr(webrtc, '_n12_cpu_cache', (None, 0.0))
    monkeypatch.setattr(webrtc, 'start_n12_cpu_monitor', lambda: None)
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    class ClockEvent:
        def is_set(self):
            return False
        def wait(self, duration):
            now[0] += duration
            return False
    assert webrtc._n12_cpu_sample()[0] is None
    with pytest.raises(Finished):
        webrtc._n12_cpu_monitor(ClockEvent(), clock=lambda: now[0])
    assert webrtc._n12_cpu_sample()[0] == 80
    now[0] += 6
    assert webrtc._n12_cpu_sample()[0] is None


def test_cpu_monitor_shutdown_resets_cache_and_stops_thread(monkeypatch):
    import threading
    from consoleagent import webrtc
    stop = threading.Event()
    entered = threading.Event()
    def run():
        entered.set()
        stop.wait()
    worker = threading.Thread(target=run)
    worker.start()
    assert entered.wait(1)
    monkeypatch.setattr(webrtc, '_n12_cpu_stop', stop)
    monkeypatch.setattr(webrtc, '_n12_cpu_worker', worker)
    monkeypatch.setattr(webrtc, '_n12_cpu_cache', (40, 1.0))
    webrtc.stop_n12_cpu_monitor()
    assert not worker.is_alive()
    assert webrtc._n12_cpu_worker is None
    assert webrtc._n12_cpu_cache == (None, 0.0)


def test_cpu_monitor_clears_cache_after_sampling_failure(monkeypatch):
    import psutil
    from consoleagent import webrtc
    class StopAfterFailure:
        def is_set(self):
            return False
        def wait(self, duration):
            assert duration == 1
            return True
    def fail(interval):
        raise OSError('falha')
    monkeypatch.setattr(psutil, 'cpu_percent', fail)
    monkeypatch.setattr(webrtc, '_n12_cpu_cache', (50, webrtc.time.monotonic()))
    webrtc._n12_cpu_monitor(StopAfterFailure())
    assert webrtc._n12_cpu_cache == (None, 0.0)


def test_remoteplay_drop_never_logs_untrusted_reason(caplog):
    from consoleagent.links import _log_remoteplay_drop
    with caplog.at_level(logging.INFO, logger='consoleagent.links'):
        _log_remoteplay_drop(SimpleNamespace(disconnect_reason='segredo privado', error='outro segredo'), 2)
    assert 'motivo=informado_nao_classificado' in caplog.text
    assert 'tentativa=2' in caplog.text
    assert 'segredo' not in caplog.text


@pytest.mark.asyncio
async def test_host_sample_preserves_cpu_timestamp(monkeypatch):
    from consoleagent import webrtc, video_quality
    sampled_at = webrtc.time.monotonic() - 4
    monkeypatch.setattr(webrtc, '_n12_cpu_sample', lambda: (40, sampled_at))
    monkeypatch.setattr(video_quality, 'sample_gpu', lambda: {'nvenc_pct': 10})
    cpu, _, timestamp = await webrtc.n12_host_sample()
    assert cpu == 40
    assert timestamp == sampled_at


@pytest.mark.asyncio
async def test_unknown_cpu_does_not_admit_software(monkeypatch):
    from consoleagent import webrtc, n12_slots, video_quality
    from consoleagent.config import N12Config
    slots = n12_slots.NvencSlots()
    reservations = [slots.try_acquire(30) for _ in range(4)]
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    monkeypatch.setattr(webrtc, '_n12_cpu_sample', lambda: (None, webrtc.time.monotonic()))
    monkeypatch.setattr(video_quality, 'sample_gpu', lambda: {'nvenc_pct': 90})
    try:
        with pytest.raises(webrtc.N12HostCapacity):
            await webrtc.n12_admission({'sdp': ''}, SimpleNamespace(receiver=None), N12Config(enabled=True))
    finally:
        for reservation in reservations:
            reservation.release()
