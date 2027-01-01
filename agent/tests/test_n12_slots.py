from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from consoleagent.n12_slots import NvencSlots


def test_mixed_fps_and_idempotent_release():
    slots = NvencSlots()
    fast = slots.try_acquire(60)
    first = slots.try_acquire(30)
    second = slots.try_acquire(30)
    assert fast and first and second and slots.used() == 4
    assert slots.try_acquire(30) is None
    fast.release()
    fast.release()
    assert slots.used() == 2
    assert slots.try_acquire(60)


def test_competing_reservations_do_not_exceed_capacity():
    slots = NvencSlots()
    barrier = Barrier(20)

    def reserve(_):
        barrier.wait()
        return slots.try_acquire(30)

    with ThreadPoolExecutor(max_workers=20) as pool:
        reservations = list(pool.map(reserve, range(20)))
    assert sum(item is not None for item in reservations) == 4
    assert slots.used() == 4


def test_encoder_lifecycle_tracks_open_and_release(monkeypatch):
    from consoleagent import video_encoder
    slots = NvencSlots()
    monkeypatch.setattr('consoleagent.n12_slots.NVENC_SLOTS', slots)
    encoder = video_encoder.HardwareH264(6000, None, 'nvenc')
    context = object()
    monkeypatch.setattr(encoder, '_open_hardware', lambda frame, bitrate: context)
    encoder.codec = encoder._open(None, 1000000)
    assert slots.used() == 1
    encoder.reset()
    assert slots.used() == 0
    encoder.reset()
    assert slots.used() == 0


def test_encoder_open_failure_does_not_leak_slot(monkeypatch):
    import pytest
    from consoleagent import video_encoder
    slots = NvencSlots()
    monkeypatch.setattr('consoleagent.n12_slots.NVENC_SLOTS', slots)
    encoder = video_encoder.HardwareH264(6000, None, 'nvenc')
    def fail(frame, bitrate):
        raise ValueError('falha')
    monkeypatch.setattr(encoder, '_open_hardware', fail)
    with pytest.raises(ValueError):
        encoder._open(None, 1000000)
    assert slots.used() == 0


def test_active_fallback_reports_high_cpu_only_with_flag(monkeypatch, caplog):
    from consoleagent.video_encoder import HardwareH264
    import psutil
    monkeypatch.setattr(psutil, 'cpu_percent', lambda interval: 90)
    encoder = HardwareH264(6000, None, 'nvenc')
    metrics = []
    encoder.n12_cpu_limit = 70
    encoder.n12_fallback_metric = metrics.append
    encoder._n12_log_cpu_fallback()
    assert not metrics
    encoder.n12_enabled = True
    encoder._n12_log_cpu_fallback()
    assert metrics == ['cpu_acima_limite']
    assert 'cpu_acima_limite' in caplog.text


def test_n12_reserves_before_hardware_open_and_releases_on_error(monkeypatch):
    import pytest
    from consoleagent.video_encoder import HardwareH264
    slots = NvencSlots(capacity=1)
    monkeypatch.setattr('consoleagent.n12_slots.NVENC_SLOTS', slots)
    encoder = HardwareH264(6000, None, 'nvenc')
    encoder.n12_enabled = True
    def fail(frame, bitrate):
        assert slots.used() == 1
        raise ValueError('falha')
    monkeypatch.setattr(encoder, '_open_hardware', fail)
    with pytest.raises(ValueError, match='falha'):
        encoder._open(None, 1000000)
    assert slots.used() == 0
    first = slots.try_acquire(30)
    with pytest.raises(ValueError, match='esgotada'):
        encoder._open(None, 1000000)
    first.release()


def test_legacy_encoder_obeys_shared_capacity_when_flag_off(monkeypatch):
    import pytest
    from consoleagent.video_encoder import HardwareH264
    slots = NvencSlots(capacity=1)
    monkeypatch.setattr('consoleagent.n12_slots.NVENC_SLOTS', slots)
    occupied = slots.try_acquire(30)
    encoder = HardwareH264(6000, None, 'nvenc')
    sentinel = object()
    opened = []
    monkeypatch.setattr(encoder, '_open_hardware', lambda frame, bitrate: opened.append(True) or sentinel)
    with pytest.raises(ValueError, match='esgotada'):
        encoder._open(None, 1000000)
    assert not opened and slots.used() == 1
    occupied.release()
    encoder.codec = encoder._open(None, 1000000)
    assert encoder.codec is sentinel and encoder.hardware == 'nvenc'
    assert slots.used() == 1 and opened == [True]
    encoder.reset()
    assert encoder.codec is None and slots.used() == 0


def test_legacy_encoder_destruction_releases_codec_and_tracking(monkeypatch):
    import gc
    import weakref
    from consoleagent.video_encoder import HardwareH264
    class Codec:
        pass
    slots = NvencSlots()
    monkeypatch.setattr('consoleagent.n12_slots.NVENC_SLOTS', slots)
    encoder = HardwareH264(6000, None, 'nvenc')
    monkeypatch.setattr(HardwareH264, '_open_hardware', lambda self, frame, bitrate: Codec())
    encoder.codec = encoder._open(None, 1000000)
    reference = weakref.ref(encoder.codec)
    assert slots.used() == 1
    del encoder
    gc.collect()
    assert reference() is None and slots.used() == 0


def test_capacity_change_preserves_active_slots():
    slots = NvencSlots(4)
    held = [slots.try_acquire(30) for _ in range(4)]
    slots.set_capacity(2)
    assert slots.used() == 4
    assert slots.try_acquire(30) is None
    for slot in held[:3]:
        slot.release()
    assert slots.try_acquire(30) is not None
    slots.set_capacity(6)
    assert slots.capacity == 6
    assert slots.try_acquire(60) is not None


def test_reduce_capacity_allows_downgrade_of_existing_60fps_slots():
    slots = NvencSlots(4)
    first = slots.try_acquire(60)
    second = slots.try_acquire(60)
    slots.set_capacity(2)
    assert first.resize(30)
    assert slots.used() == 3
    assert second.resize(30)
    assert slots.used() == 2
    assert slots.try_acquire(30) is None
