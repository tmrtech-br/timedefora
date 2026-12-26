import asyncio
from types import SimpleNamespace
import pytest


def test_legacy_full_capacity_preserves_previous_peer(monkeypatch):
    from consoleagent import n12_slots, webrtc
    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    leases = [slots.try_acquire(30) for _ in range(4)]
    hub = webrtc.WebRtcHub(prefer_h264=True, video_h264_hardware='nvenc')
    previous = {'session_id': 'old'}
    hub.peers['console'] = previous
    async def forbidden(*args, **kwargs):
        raise AssertionError('não deve substituir o peer')
    monkeypatch.setattr(hub, '_answer', forbidden)
    with pytest.raises(webrtc.N12HostCapacity):
        asyncio.run(hub.answer('console', 'new', {'sdp': '', 'type': 'offer'},
                               SimpleNamespace(video_fps=30, video_max_width=1280)))
    assert hub.peers['console'] is previous
    assert slots.used() == 4
    for lease in leases:
        lease.release()


def test_legacy_reserves_before_negotiation_and_releases_on_error(monkeypatch):
    from consoleagent import n12_slots, webrtc
    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    hub = webrtc.WebRtcHub(prefer_h264=True, video_h264_hardware='nvenc')
    async def fail(*args, **kwargs):
        assert slots.used() == 1
        assert kwargs['legacy_slot'] is not None
        raise RuntimeError('failed')
    async def close(*args):
        pass
    monkeypatch.setattr(hub, '_answer', fail)
    monkeypatch.setattr(hub, 'close', close)
    with pytest.raises(RuntimeError, match='failed'):
        asyncio.run(hub.answer('console', 'new', {'sdp': '', 'type': 'offer'},
                               SimpleNamespace(video_fps=30, video_max_width=1280)))
    assert slots.used() == 0


def test_budget_is_explicitly_process_local():
    import subprocess
    import sys
    from consoleagent import n12_slots
    slots = n12_slots.NVENC_SLOTS
    reservations = [slots.try_acquire(30) for _ in range(4)]
    assert all(reservations)
    try:
        child = subprocess.run([sys.executable, '-c',
            'from consoleagent.n12_slots import NVENC_SLOTS; '
            'print("available" if NVENC_SLOTS.try_acquire(30) else "full")'],
            check=True, capture_output=True, text=True, timeout=10)
        assert child.stdout.strip() == 'available'  # Uma instância por PC é requisito operacional.
    finally:
        for reservation in reservations:
            reservation.release()


def test_recreation_keeps_preallocated_slot_until_peer_release(monkeypatch):
    from consoleagent import n12_slots, video_encoder
    slots = n12_slots.NvencSlots(capacity=1)
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    reservation = slots.try_acquire(30)
    encoder = video_encoder.HardwareH264(6000, None, 'nvenc')
    encoder.n12_preallocated_slot = reservation
    monkeypatch.setattr(encoder, '_open_hardware', lambda frame, bitrate: object())
    encoder.codec = encoder._open(None, 1000000)
    encoder._pending_recreation_reason = 'bitrate'
    encoder.reset()
    assert slots.used() == 1
    assert slots.try_acquire(30) is None
    encoder.codec = encoder._open(None, 1000000)
    encoder._pending_recreation_reason = 'bitrate'
    encoder.reset()
    assert slots.used() == 1
    reservation.release()
    assert slots.used() == 0


def test_same_process_hubs_share_reservations_and_defer_fifth(monkeypatch):
    from consoleagent import n12_slots, webrtc
    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    hubs = [webrtc.WebRtcHub(prefer_h264=True, video_h264_hardware='nvenc') for _ in range(2)]
    async def scenario():
        ready, release = asyncio.Event(), asyncio.Event()
        entered = []
        async def negotiate(*args, **kwargs):
            entered.append(kwargs['legacy_slot'])
            if len(entered) == 4:
                ready.set()
            await release.wait()
            return {}, 'ok'
        for hub in hubs:
            monkeypatch.setattr(hub, '_answer', negotiate)
        offer = {'sdp': '', 'type': 'offer'}
        link = SimpleNamespace(video_fps=30, video_max_width=1280)
        tasks = [asyncio.create_task(hubs[i % 2].answer(str(i), str(i), offer, link)) for i in range(4)]
        try:
            await asyncio.wait_for(ready.wait(), 5)
            with pytest.raises(webrtc.N12HostCapacity):
                await hubs[0].answer('fifth', 'fifth', offer, link)
            assert slots.used() == 4
        finally:
            release.set()
            await asyncio.gather(*tasks)
        assert slots.used() == 0
    asyncio.run(scenario())


def test_n12_does_not_switch_if_reservation_races(monkeypatch):
    from collections import Counter, deque
    import threading
    from consoleagent import n12_slots, webrtc
    from consoleagent.config import N12Config
    clock = [10.0]
    class Slots:
        def used(self): return 0
        def try_acquire(self, fps): return None
    class Track:
        readyState = 'live'
        fallback = False
        recoverable = True
        n12_recovery_ready = False
        last_change = None
        n8_remb_enabled = False
        _state_lock = threading.RLock()
        bandwidth_samples = deque()
        def use_fallback(self, reason):
            raise AssertionError('troca sem reserva')
    track = Track()
    candidate = SimpleNamespace(type='relay')
    pair = SimpleNamespace(local_candidate=SimpleNamespace(type='host'), remote_candidate=candidate)
    ice = SimpleNamespace(_connection=SimpleNamespace(_nominated={1: pair}))
    sender = SimpleNamespace(transport=SimpleNamespace(transport=ice), _RTCRtpSender__rtt=0.05)
    context = {'config': N12Config(enabled=True, n12_relay_cap=True), 'fps': 30,
               'compatible': True, 'metrics': Counter(), 'encoders': []}
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', Slots())
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    async def sample(*args): return {'nvenc_pct': 10}
    async def tick(seconds):
        clock[0] += seconds
        if clock[0] >= 23: track.readyState = 'ended'
    monkeypatch.setattr(webrtc.asyncio, 'to_thread', sample)
    monkeypatch.setattr(webrtc.asyncio, 'sleep', tick)
    asyncio.run(webrtc.n12_control(track, sender, context))
    assert not track.fallback
    assert context['metrics']['capacidade_aguardando'] >= 1


def test_n12_switch_reserves_before_track_transition(monkeypatch):
    from collections import Counter, deque
    import threading
    from consoleagent import n12_slots, webrtc
    from consoleagent.config import N12Config
    slots = n12_slots.NvencSlots()
    encoder = SimpleNamespace(max_bitrate=8_000_000, session_ceiling=8_000_000, target_bitrate=6_000_000)
    clock = [10.0]
    class Track:
        readyState = 'live'
        fallback = False
        recoverable = True
        n12_recovery_ready = False
        last_change = None
        n8_remb_enabled = False
        _state_lock = threading.RLock()
        bandwidth_samples = deque()
        def use_fallback(self, reason):
            assert slots.used() == 1
            assert encoder.n12_preallocated_slot is not None
            self.fallback = True
            self.last_change = clock[0]
    track = Track()
    pair = SimpleNamespace(local_candidate=SimpleNamespace(type='host'), remote_candidate=SimpleNamespace(type='relay'))
    ice = SimpleNamespace(_connection=SimpleNamespace(_nominated={1: pair}))
    sender = SimpleNamespace(transport=SimpleNamespace(transport=ice), _RTCRtpSender__rtt=0.05)
    context = {'config': N12Config(enabled=True, n12_relay_cap=True), 'fps': 30,
               'compatible': True, 'metrics': Counter(), 'encoders': [encoder], 'entry': {}}
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    monkeypatch.setattr(webrtc, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    async def sample(*args): return {'nvenc_pct': 10}
    async def tick(seconds):
        clock[0] += seconds
        if clock[0] >= 23: track.readyState = 'ended'
    monkeypatch.setattr(webrtc.asyncio, 'to_thread', sample)
    monkeypatch.setattr(webrtc.asyncio, 'sleep', tick)
    asyncio.run(webrtc.n12_control(track, sender, context))
    assert track.fallback and context['entry']['n12_slot'] is context['slot']
    context['slot'].release()
    assert slots.used() == 0


@pytest.mark.parametrize('direct_first', [True, False])
def test_five_mixed_direct_and_four_encodes(monkeypatch, direct_first):
    from consoleagent import n12_policy, n12_slots, webrtc
    from consoleagent.config import N12Config
    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    monkeypatch.setattr(n12_policy, 'source_compatible', lambda *args: True)
    monkeypatch.setattr(n12_policy, 'source_profile_name', lambda *args: 'main')
    monkeypatch.setattr(n12_policy, 'h264_decision_details', lambda *args: (None, None, []))
    link = SimpleNamespace(video_fps=30, encoded_video_track=lambda track: track, receiver=SimpleNamespace(encoded=object(), _session=SimpleNamespace(codec='h264')))
    sample = (10, {'nvenc_pct': 10}, webrtc.time.monotonic())
    async def direct():
        return await webrtc.n12_admission({'sdp': ''}, link, N12Config(enabled=True), host_sample=sample)
    context = asyncio.run(direct()) if direct_first else None
    leases = [slots.try_acquire(30) for _ in range(4)]
    if not direct_first:
        context = asyncio.run(direct())
    assert all(leases) and context['mode'] == 'passthrough' and context['slot'] is None
    assert slots.used() == 4 and slots.try_acquire(30) is None
    for lease in leases:
        lease.release()
    assert slots.used() == 0


def test_fallback_recovers_after_capacity_without_busy_retry(monkeypatch):
    from consoleagent import video_encoder as ve
    slots = ve.FallbackSlots(1)
    slots.acquire()
    encoder = ve.HardwareH264(4000, 'veryfast', 'nvenc')
    encoder.fallback_slots = slots
    clock = [100.0]
    attempts = []
    monkeypatch.setattr(ve.time, 'monotonic', lambda: clock[0])
    def encode(self, frame, force):
        if self.hardware:
            raise ValueError('hardware')
        attempts.append(clock[0])
        self.codec = self._open(frame, 1000)
        yield b'frame'
    monkeypatch.setattr(ve.PresetH264, '_encode_frame', encode)
    monkeypatch.setattr(ve.PresetH264, '_open', lambda *args: object())
    frame = SimpleNamespace(width=1280, height=720)
    assert list(encoder._encode_frame(frame, False)) == []
    assert slots.used == 1
    assert list(encoder._encode_frame(frame, False)) == []
    assert attempts == [100.0]
    slots.release()
    clock[0] += 1.0
    assert list(encoder._encode_frame(frame, False)) == [b'frame']
    assert slots.used == 1 and len(attempts) == 2
    encoder.close_fallback()
    assert slots.used == 0


def test_fallback_cancellation_does_not_reactivate(monkeypatch):
    from consoleagent import video_encoder as ve
    slots = ve.FallbackSlots(1)
    slots.acquire()
    encoder = ve.HardwareH264(4000, 'veryfast', 'nvenc')
    encoder.fallback_slots = slots
    attempts = []
    clock = [100.0]
    monkeypatch.setattr(ve.time, 'monotonic', lambda: clock[0])
    def encode(self, frame, force):
        attempts.append(self.hardware)
        if self.hardware:
            raise ValueError('hardware')
        self.codec = self._open(frame, 1000)
        yield b'frame'
    monkeypatch.setattr(ve.PresetH264, '_encode_frame', encode)
    monkeypatch.setattr(ve.PresetH264, '_open', lambda *args: object())
    frame = SimpleNamespace(width=1280, height=720)
    assert list(encoder._encode_frame(frame, False)) == []
    encoder.close_fallback()
    slots.release()
    clock[0] += 2
    assert list(encoder._encode_frame(frame, False)) == []
    assert slots.used == 0 and len(attempts) == 2


def test_legacy_sixty_uses_extra_point_only_when_available(monkeypatch):
    from consoleagent import n12_slots, webrtc
    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    hub = webrtc.WebRtcHub(prefer_h264=True, video_h264_hardware='nvenc')
    costs = []
    async def negotiate(*args, **kwargs):
        costs.append(kwargs['legacy_slot']._cost)
        return {}, 'ok'
    monkeypatch.setattr(hub, '_answer', negotiate)
    offer = {'sdp': '', 'type': 'offer'}
    link = SimpleNamespace(video_fps=60, video_max_width=1280)
    asyncio.run(hub.answer('first', 'first', offer, link))
    held = [slots.try_acquire(30) for _ in range(3)]
    asyncio.run(hub.answer('second', 'second', offer, link))
    assert costs == [2, 1] and slots.used() == 3
    for item in held: item.release()
    assert slots.used() == 0


def test_n12_software_capacity_is_reserved_before_replacing_peer(monkeypatch):
    from collections import Counter
    from consoleagent import n12_policy, webrtc
    from consoleagent.config import N12Config
    config = N12Config(enabled=True)
    hub = webrtc.WebRtcHub(video_h264_fallback_limit=1)
    previous = {'session_id': 'old'}
    hub.peers['console'] = previous
    hub.fallback_slots.acquire()
    monkeypatch.setattr(n12_policy, 'offer_has_h264', lambda sdp: True)
    monkeypatch.setattr(n12_policy, 'offer_has_supported_h264', lambda sdp: True)
    async def sample(): return (10, {'nvenc_pct': 90}, 0)
    async def admission(*args, **kwargs):
        return {'mode': 'software', 'slot': None, 'config': config, 'fps': 30,
                'profile': 'main', 'compatible': False, 'metrics': Counter()}
    async def forbidden(*args, **kwargs): raise AssertionError('peer substituído sem vaga')
    monkeypatch.setattr(webrtc, 'n12_host_sample', sample)
    monkeypatch.setattr(webrtc, 'n12_admission', admission)
    monkeypatch.setattr(hub, '_answer', forbidden)
    with pytest.raises(webrtc.N12HostCapacity):
        asyncio.run(hub.answer('console', 'new', {'sdp': 'offer', 'type': 'offer'},
                               SimpleNamespace(n12_auto_video=config)))
    assert hub.peers['console'] is previous and hub.fallback_slots.used == 1
    hub.fallback_slots.release()


def test_software_lease_is_idempotent_and_released_on_negotiation_error(monkeypatch):
    from collections import Counter
    from consoleagent import n12_policy, webrtc
    from consoleagent.config import N12Config
    config = N12Config(enabled=True)
    hub = webrtc.WebRtcHub(video_h264_fallback_limit=1)
    monkeypatch.setattr(n12_policy, 'offer_has_h264', lambda sdp: True)
    monkeypatch.setattr(n12_policy, 'offer_has_supported_h264', lambda sdp: True)
    async def sample(): return (10, {'nvenc_pct': 90}, 0)
    async def admission(*args, **kwargs):
        return {'mode': 'software', 'slot': None, 'config': config, 'fps': 30,
                'profile': 'main', 'compatible': False, 'metrics': Counter()}
    async def failure(*args, **kwargs):
        assert hub.fallback_slots.used == 1
        lease = kwargs['software_lease']
        lease.release()
        lease.release()
        raise RuntimeError('falha simulada')
    async def close(*args): pass
    monkeypatch.setattr(webrtc, 'n12_host_sample', sample)
    monkeypatch.setattr(webrtc, 'n12_admission', admission)
    monkeypatch.setattr(hub, '_answer', failure)
    monkeypatch.setattr(hub, 'close', close)
    with pytest.raises(RuntimeError, match='falha simulada'):
        asyncio.run(hub.answer('console', 'new', {'sdp': 'offer', 'type': 'offer'},
                               SimpleNamespace(n12_auto_video=config)))
    assert hub.fallback_slots.used == 0


def test_preallocated_slot_cannot_open_two_encoders(monkeypatch):
    from consoleagent import n12_slots, video_encoder
    slots = n12_slots.NvencSlots(capacity=1)
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    lease = slots.try_acquire(30)
    first = video_encoder.HardwareH264(6000, None, 'nvenc')
    second = video_encoder.HardwareH264(6000, None, 'nvenc')
    first.n12_preallocated_slot = second.n12_preallocated_slot = lease
    opened = []
    monkeypatch.setattr(video_encoder.HardwareH264, '_open_hardware', lambda self, *args: opened.append(self) or object())
    first.codec = first._open(None, 1000000)
    with pytest.raises(ValueError, match='esgotada'):
        second._open(None, 1000000)
    assert opened == [first] and slots.used() == 1
    first.close_fallback()
    assert slots.used() == 0


def test_software_lease_cannot_be_shared_by_two_encoders():
    from consoleagent.video_encoder import FallbackSlots, HardwareH264
    slots = FallbackSlots(1)
    lease = slots.reserve()
    first = HardwareH264(4000, None, 'nvenc')
    second = HardwareH264(4000, None, 'nvenc')
    assert lease.claim(first)
    assert lease.claim(first)
    assert not lease.claim(second)
    lease.release()
    lease.release()
    assert slots.used == 0


@pytest.mark.parametrize('direct_first', [True, False])
def test_five_mixed_admissions_keep_existing_sessions(monkeypatch, direct_first):
    from collections import Counter
    from consoleagent import n12_policy, n12_slots, webrtc
    from consoleagent.config import N12Config
    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    monkeypatch.setattr(n12_policy, 'offer_has_h264', lambda _: True)
    monkeypatch.setattr(n12_policy, 'offer_has_supported_h264', lambda _: True)
    config = N12Config(enabled=True)
    hub = webrtc.WebRtcHub(prefer_h264=True, video_h264_hardware='nvenc')
    async def sample(): return 10, {'nvenc_pct': 10}, 0
    async def admission(*args, **kwargs):
        return {'mode': 'passthrough', 'slot': None, 'config': config, 'fps': 30,
                'profile': 'main', 'compatible': True, 'metrics': Counter()}
    monkeypatch.setattr(webrtc, 'n12_host_sample', sample)
    monkeypatch.setattr(webrtc, 'n12_admission', admission)
    async def scenario():
        release = asyncio.Event()
        entered = []
        async def negotiate(console_id, *args, **kwargs):
            entered.append(console_id)
            await release.wait()
            return {}, 'ok'
        monkeypatch.setattr(hub, '_answer', negotiate)
        offer = {'sdp': 'offer', 'type': 'offer'}
        legacy = SimpleNamespace(video_fps=30, video_max_width=1280)
        direct = SimpleNamespace(video_fps=30, video_max_width=1280, n12_auto_video=config)
        links = ([direct] + [legacy] * 4) if direct_first else ([legacy] * 4 + [direct])
        tasks = []
        try:
            for index, link in enumerate(links):
                tasks.append(asyncio.create_task(hub.answer(str(index), str(index), offer, link)))
                await asyncio.sleep(0)
            for _ in range(20):
                if len(entered) == 5: break
                await asyncio.sleep(0)
            assert len(entered) == 5 and slots.used() == 4
            with pytest.raises(webrtc.N12HostCapacity):
                await hub.answer('overflow', 'overflow', offer, legacy)
            assert all(not task.done() for task in tasks) and slots.used() == 4
        finally:
            release.set()
            await asyncio.gather(*tasks)
        assert slots.used() == 0
    asyncio.run(scenario())


def test_saturated_concurrent_reconnections_preserve_peers_then_recover(monkeypatch):
    from consoleagent import n12_slots, webrtc
    class MeasuredSlots(n12_slots.NvencSlots):
        peak = 0
        def try_acquire(self, fps):
            result = super().try_acquire(fps)
            self.peak = max(self.peak, self.used())
            return result
    slots = MeasuredSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    hub = webrtc.WebRtcHub(prefer_h264=True, video_h264_hardware='nvenc')
    previous = {}
    for index in range(4):
        reservation = slots.try_acquire(30)
        previous[str(index)] = {'session_id': 'old', 'n12_slot': reservation}
    hub.peers.update(previous)
    link = SimpleNamespace(video_fps=30, video_max_width=1280)
    async def scenario():
        async def attach(console, session, *args, **kwargs):
            hub.peers[console] = {'session_id': session, 'n12_slot': kwargs['legacy_slot']}
            return {}, 'ok'
        monkeypatch.setattr(hub, '_answer', attach)
        outcomes = await asyncio.gather(*(hub.answer(str(i), 'new', {}, link) for i in range(4)),
                                        return_exceptions=True)
        assert all(isinstance(item, webrtc.N12HostCapacity) for item in outcomes)
        assert all(hub.peers[key] is value for key, value in previous.items())
        assert slots.used() == slots.peak == 4
        previous['0']['n12_slot'].release()
        hub.peers.pop('0')
        await hub.answer('0', 'new', {}, link)
        assert slots.used() == 4 and slots.peak == 4
        hub.peers['0']['n12_slot'].release()
        hub.peers['0']['n12_slot'].release()
        for key in ('1', '2', '3'):
            previous[key]['n12_slot'].release()
        assert slots.used() == 0
    asyncio.run(scenario())


def test_automatic_direct_fallback_respects_reservation_guard():
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    track = EncodedH264Buffer().make_track(lambda: None, SimpleNamespace(stop=lambda: None))
    track.on_fallback_request = lambda: False
    track.use_fallback('dano')
    assert not track.fallback
    track.on_fallback_request = lambda: True
    track.use_fallback('dano')
    assert track.fallback
    track.stop()


@pytest.mark.parametrize('occupied,expected_fps,expected_used', [(2, 60, 4), (3, 30, 4)])
def test_n12_sixty_falls_back_to_thirty_if_only_one_point_left(monkeypatch, occupied, expected_fps, expected_used):
    from consoleagent import n12_policy, n12_slots, webrtc
    from consoleagent.config import N12Config
    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    monkeypatch.setattr(n12_policy, 'source_compatible', lambda *args: False)
    monkeypatch.setattr(n12_policy, 'source_profile_name', lambda *args: None)
    monkeypatch.setattr(n12_policy, 'h264_decision_details', lambda *args: (None, None, []))
    leases = [slots.try_acquire(30) for _ in range(occupied)]
    link = SimpleNamespace(video_fps=60, receiver=SimpleNamespace(encoded=object(), _session=SimpleNamespace(codec='h264')))
    context = asyncio.run(webrtc.n12_admission({'sdp': ''}, link, N12Config(enabled=True),
                                              host_sample=(10, {'nvenc_pct': 10}, webrtc.time.monotonic())))
    assert context['mode'] == 'nvenc' and context['fps'] == expected_fps
    assert slots.used() == expected_used
    context['slot'].release()
    for lease in leases: lease.release()
    assert slots.used() == 0


def test_direct_track_waits_without_decoding_until_reservation_returns():
    from unittest.mock import AsyncMock
    import av
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    fallback = SimpleNamespace(recv=AsyncMock(return_value=av.VideoFrame(16, 16, 'yuv420p')),
                               stop=lambda: None)
    track = EncodedH264Buffer().make_track(lambda: None, fallback)
    available = [False]
    track.on_fallback_request = lambda: available[0]
    async def scenario():
        task = asyncio.create_task(track.recv())
        try:
            await asyncio.sleep(2.2)
            assert not task.done() and not track.fallback
            fallback.recv.assert_not_awaited()
            available[0] = True
            frame = await asyncio.wait_for(task, 3)
            assert frame.width == 16 and track.fallback
            fallback.recv.assert_awaited_once()
        finally:
            if not task.done(): task.cancel()
            track.stop()
    asyncio.run(scenario())


def test_n12_compatible_source_without_direct_track_requires_reservation(monkeypatch):
    from consoleagent import n12_policy, n12_slots, webrtc
    from consoleagent.config import N12Config
    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    monkeypatch.setattr(n12_policy, 'source_compatible', lambda *args: True)
    monkeypatch.setattr(n12_policy, 'h264_decision_details', lambda *args: (None, None, []))
    link = SimpleNamespace(video_fps=30, receiver=SimpleNamespace(encoded=object(), _session=SimpleNamespace(codec='h264')))
    context = asyncio.run(webrtc.n12_admission({'sdp': ''}, link, N12Config(enabled=True),
                                              host_sample=(10, {'nvenc_pct': 10}, webrtc.time.monotonic())))
    assert context['mode'] == 'nvenc' and context['slot'] is not None and slots.used() == 1
    context['slot'].release()
    assert slots.used() == 0


@pytest.mark.asyncio
async def test_n12_automatic_fallback_notifies_and_waits_for_capacity(monkeypatch):
    from unittest.mock import AsyncMock
    import av
    from aiortc import RTCConfiguration, RTCPeerConnection
    from aiortc.sdp import SessionDescription
    from consoleagent import n12_slots, webrtc, video_quality
    from consoleagent.config import N12Config
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    from test_h264_main import main_codec
    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', AsyncMock())
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', AsyncMock())
    monkeypatch.setattr(webrtc, '_n12_cpu_sample', lambda: (10, webrtc.time.monotonic()))
    monkeypatch.setattr(video_quality, 'sample_gpu', lambda: {'nvenc_pct': 10})
    buffer = EncodedH264Buffer()
    buffer._parameters[7] = b'\x00\x00\x00\x01\x67\x4d\x40\x1f'
    frame = av.VideoFrame(16, 16, 'yuv420p')
    link = SimpleNamespace(running=True, video_fps=30, video_max_width=1280,
                           video_frame=lambda: frame,
                           receiver=SimpleNamespace(encoded=buffer, _session=SimpleNamespace(codec='h264')),
                           n12_auto_video=N12Config(enabled=True))
    link.encoded_video_track = lambda fallback: buffer.make_track(lambda: None, fallback)
    browser = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    hub = webrtc.WebRtcHub(audio=False)
    leases = [slots.try_acquire(30) for _ in range(4)]
    try:
        browser.addTransceiver('video', direction='recvonly')
        offer = SessionDescription.parse((await browser.createOffer()).sdp)
        offer.media[0].rtp.codecs = [main_codec()]
        offer.media[0].fmt = [110]
        await hub.answer('console', 'old', {'type': 'offer', 'sdp': str(offer)}, link)
        entry = hub.peers['console']
        sent = []
        entry['control_channel'] = SimpleNamespace(readyState='open', send=sent.append)
        entry['video'].use_fallback('codec_incompativel', block_direct=True)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not entry['video'].fallback and hub.peers['console'] is entry
        assert slots.used() == 4 and any('capacidade_esgotada' in message for message in sent)
        leases.pop().release()
        entry['video'].use_fallback('codec_incompativel', block_direct=True)
        assert entry['video'].fallback and slots.used() == 4
    finally:
        for lease in leases: lease.release()
        await hub.confirm_closed('console')
        await browser.close()
    assert slots.used() == 0


def test_pending_ceiling_fallback_retries_when_slot_returns():
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    track = EncodedH264Buffer().make_track(lambda: None, SimpleNamespace(stop=lambda: None))
    available = [False]
    track.on_fallback_request = lambda: available[0]
    track.use_fallback('teto')
    assert not track.fallback and track.pending_fallback
    available[0] = True
    track.retry_pending_fallback(force=True)
    assert track.fallback and not track.pending_fallback
    track.stop()


def test_incompatible_direct_packets_are_held_while_capacity_is_unavailable():
    import av
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    buffer = EncodedH264Buffer()
    async def fallback_recv(): return av.VideoFrame(16, 16, 'yuv420p')
    track = buffer.make_track(lambda: None, SimpleNamespace(recv=fallback_recv, stop=lambda: None))
    track.configure_codec(SimpleNamespace(mimeType='video/H264', parameters={'profile-level-id': '42e01f'}))
    available = [False]
    track.on_fallback_request = lambda: available[0]
    buffer.push(b'\x00\x00\x01\x67\x64\x00\x1f\x00\x00\x01\x68\xce\x00\x00\x01\x65\x88')
    async def scenario():
        task = asyncio.create_task(track.recv())
        try:
            await asyncio.sleep(.15)
            assert not task.done() and track.pending_fallback and not track.fallback
            available[0] = True
            frame = await asyncio.wait_for(task, 2)
            assert isinstance(frame, av.VideoFrame) and track.fallback
        finally:
            if not task.done(): task.cancel()
            track.stop()
    asyncio.run(scenario())




def test_vp8_only_admission_does_not_consume_nvenc(monkeypatch):
    from consoleagent import n12_slots, webrtc
    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    held = [slots.try_acquire(30) for _ in range(4)]
    hub = webrtc.WebRtcHub(prefer_h264=True, video_h264_hardware='nvenc')
    async def answer(*args, **kwargs):
        assert 'legacy_slot' not in kwargs
        return {}, 'ok'
    monkeypatch.setattr(hub, '_answer', answer)
    sdp = ('v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'
           'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 VP8/90000\r\n')
    assert asyncio.run(hub.answer('c', 's', {'type': 'offer', 'sdp': sdp},
                                  SimpleNamespace(video_fps=30, video_max_width=1280))) == ({}, 'ok')
    assert slots.used() == 4
    for lease in held: lease.release()


def test_quality_nvenc_admission_reserves_even_without_prefer_h264(monkeypatch):
    from consoleagent import n12_slots, webrtc
    from consoleagent.video_quality import QualityExperiment
    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    leases = [slots.try_acquire(30) for _ in range(4)]
    hub = webrtc.WebRtcHub(prefer_h264=False, video_h264_hardware=None)
    sdp = ('v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n'
           'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 H264/90000\r\n')
    link = SimpleNamespace(video_fps=30, video_max_width=1280,
                           video_quality_experiment=QualityExperiment(enabled=True, mode='encode'))
    with pytest.raises(webrtc.N12HostCapacity):
        asyncio.run(hub.answer('c', 's', {'type': 'offer', 'sdp': sdp}, link))
    assert slots.used() == 4
    for lease in leases: lease.release()
