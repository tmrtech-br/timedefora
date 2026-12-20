import logging
from types import SimpleNamespace

import pytest


def test_cpu_cache_requires_complete_fresh_window(monkeypatch):
    import psutil
    from consoleagent import webrtc

    class Finished(BaseException):
        pass

    reads = iter((15, 80, 30))
    def sample(interval):
        assert interval == 1.0
        try:
            return next(reads)
        except StopIteration:
            raise Finished()

    monkeypatch.setattr(psutil, 'cpu_percent', sample)
    monkeypatch.setattr(webrtc, '_n12_cpu_cache', (None, 0.0))
    monkeypatch.setattr(webrtc, '_n12_cpu_worker', SimpleNamespace(is_alive=lambda: True))
    assert webrtc._n12_cpu_sample()[0] is None
    with pytest.raises(Finished):
        webrtc._n12_cpu_monitor()
    assert webrtc._n12_cpu_sample()[0] == 80
    monkeypatch.setattr(webrtc, '_n12_cpu_cache', (80, webrtc.time.monotonic() - 6))
    assert webrtc._n12_cpu_sample()[0] is None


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
