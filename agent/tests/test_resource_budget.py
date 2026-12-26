"""#268: concorrência offline, sem sockets, encoder real ou hardware."""
from concurrent.futures import ThreadPoolExecutor
import asyncio
from fractions import Fraction
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from consoleagent.resource_budget import BudgetPolicy, ResourceBudget, Resources, ResourceDenied


@pytest.fixture
def independent_nvenc(monkeypatch):
    """Isola o orçamento NVENC dos testes do contrato ResourceBudget de cinco leases."""
    from consoleagent import n12_slots
    slots = n12_slots.NvencSlots(capacity=10)
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    yield slots
    assert slots.used() == 0


def budget(**overrides):
    policy = dict(total=Resources(10, 5, 1000, 10),
                  per_session=Resources(1, 1, 100, 1),
                  software_extra=Resources(2, 0, 50, 0), software_limit=1,
                  max_sessions=5, max_inflight=1)
    policy.update(overrides)
    result = ResourceBudget(BudgetPolicy(**policy))
    result.pressure(cpu=0.1, gpu=0.1, memory=0.1)
    return result


@pytest.mark.parametrize('count', [1, 3, 5])
def test_fifth_preserved_sixth_cannot_change_existing_allocations(count):
    controller = budget()
    leases = [controller.admit() for _ in range(count)]
    assert controller.snapshot()['sessions'] == count
    assert controller.snapshot()['allocated'] == dict(cpu=count, encoder=count, memory=100 * count, queues=count)
    if count == 5:
        before = controller.snapshot()['allocated']
        with pytest.raises(ResourceDenied, match='session_limit'):
            controller.admit()
        assert controller.snapshot()['allocated'] == before
    for lease in leases:
        lease.release()
    assert controller.snapshot()['sessions'] == 0


def test_concurrent_admission_and_fallback_are_atomic():
    controller = budget()
    def admit(_):
        try:
            return controller.admit()
        except ResourceDenied:
            return None
    with ThreadPoolExecutor(max_workers=8) as pool:
        leases = [lease for lease in pool.map(admit, range(30)) if lease]
        def fallback(lease):
            try:
                lease.software()
                return True
            except ResourceDenied:
                return False
        assert sum(pool.map(fallback, leases)) == 1
    assert len(leases) == 5
    assert controller.snapshot()['software_sessions'] == 1


def test_software_admission_denied_atomically_and_fallback_cpu_budget():
    controller = budget(total=Resources(3, 5, 1000, 10), software_limit=5)
    first = controller.admit(software=True)
    assert controller.snapshot()['allocated']['cpu'] == 3
    with pytest.raises(ResourceDenied, match='resources'):
        controller.admit(software=True)
    assert controller.snapshot()['sessions'] == 1
    first.release()
    hardware = controller.admit()
    controller.admit()
    with pytest.raises(ResourceDenied, match='software_resources'):
        hardware.software()
    assert controller.snapshot()['software_sessions'] == 0


def test_software_slot_denial_rolls_back_new_lease():
    controller = budget()
    controller.admit(software=True)
    before = controller.snapshot()['allocated']
    with pytest.raises(ResourceDenied, match='software_limit'):
        controller.admit(software=True)
    assert controller.snapshot()['sessions'] == 1
    assert controller.snapshot()['allocated'] == before


def test_pressure_stale_unknown_and_saturation_fail_closed():
    now = [0.0]
    controller = ResourceBudget(budget().policy, clock=lambda: now[0])
    with pytest.raises(ResourceDenied, match='pressure_unknown'):
        controller.admit()
    controller.pressure(cpu=.9, gpu=.1, memory=.1)
    with pytest.raises(ResourceDenied, match='pressure_high'):
        controller.admit()
    controller.pressure(cpu=.1, gpu=.1, memory=.1)
    lease = controller.admit()
    now[0] = 31
    with pytest.raises(ResourceDenied, match='pressure_stale'):
        controller.admit()
    lease.software()
    assert controller.snapshot()['software_sessions'] == 1


@pytest.mark.parametrize('sample', ['stale', 'invalid', 'missing'])
def test_unknown_pressure_preserves_active_encoder_fallback(sample, monkeypatch):
    from consoleagent.video_encoder import HardwareH264, PresetH264
    now = [0.0]
    controller = ResourceBudget(budget().policy, clock=lambda: now[0])
    controller.pressure(cpu=.1, gpu=.1, memory=.1)
    lease = controller.admit()
    other = controller.admit()
    if sample == 'stale':
        now[0] = 31
    elif sample == 'invalid':
        controller.pressure(cpu=float('nan'), gpu=.1, memory=.1)
    else:
        controller.pressure(cpu=None, gpu=None, memory=None)
    def injected(self, frame, keyframe):
        if self.hardware:
            raise ValueError('falha injetada')
        yield b'qa'
    monkeypatch.setattr(PresetH264, '_encode_frame', injected)
    encoder = HardwareH264(4000, 'veryfast', 'nvenc')
    encoder.resource_lease = lease
    assert list(encoder._encode_frame(SimpleNamespace(width=1280, height=720), False)) == [b'qa']
    assert controller.snapshot()['sessions'] == 2
    assert controller.snapshot()['software_sessions'] == 1
    with pytest.raises(ResourceDenied, match='software_limit'):
        other.software()
    with pytest.raises(ResourceDenied, match='pressure_'):
        controller.admit()


@pytest.mark.parametrize('total', [Resources(1,5,1000,10), Resources(10,1,1000,10),
                                  Resources(10,5,100,10), Resources(10,5,1000,1)])
def test_each_resource_is_reserved(total):
    controller = budget(total=total)
    controller.admit()
    with pytest.raises(ResourceDenied, match='resources'):
        controller.admit()


def test_bounded_frames_release_and_fair_selective_signal():
    controller = budget()
    first, second = controller.admit(), controller.admit()
    assert first.begin_frame()
    assert not first.begin_frame()
    assert second.begin_frame()
    first.end_frame()
    second.end_frame()
    controller.pressure(cpu=.9, gpu=.1, memory=.1)
    assert [controller.quality_signal() for _ in range(4)] == [first.token, second.token] * 2
    first.release()
    first.release()
    with pytest.raises(ResourceDenied, match='lease_closed'):
        first.software()
    assert not first.begin_frame()
    assert controller.quality_signal() == second.token


def test_sixth_requires_policy_and_resources():
    with pytest.raises(ValueError):
        budget(max_sessions=6)
    controller = budget(max_sessions=6, extra_sessions_approved=True, total=Resources(10,6,1000,10))
    leases = [controller.admit() for _ in range(6)]
    assert len(leases) == 6


@pytest.mark.parametrize('value', [float('nan'), float('inf'), -1, True])
def test_invalid_resources_rejected(value):
    with pytest.raises(ValueError):
        Resources(value, 1, 1, 1)


def test_hardware_failure_reserves_software_before_fallback(monkeypatch, caplog):
    from consoleagent.video_encoder import HardwareH264, PresetH264
    controller = budget()
    calls = []
    def injected(self, frame, keyframe):
        calls.append(self.hardware)
        if self.hardware:
            raise ValueError('falha injetada, sem encoder real')
        yield b'qa'
    monkeypatch.setattr(PresetH264, '_encode_frame', injected)
    first, second = HardwareH264(4000, 'veryfast', 'nvenc'), HardwareH264(4000, 'veryfast', 'nvenc')
    first.resource_lease, second.resource_lease = controller.admit(), controller.admit()
    assert list(first._encode_frame(SimpleNamespace(width=1280, height=720), False)) == [b'qa']
    with pytest.raises(ResourceDenied, match='software_limit'):
        list(second._encode_frame(SimpleNamespace(width=1280, height=720), False))
    assert second.hardware == 'nvenc'
    assert calls == ['nvenc', None, 'nvenc']
    assert '1280x720' in caplog.text
    assert '30fps' in caplog.text
    assert 'fallback libx264' in caplog.text
    assert controller.snapshot()['software_sessions'] == 1


def test_encoder_queue_drops_excess_and_failed_encode_balances_inflight():
    from consoleagent.resource_budget import BudgetedEncoder
    controller = budget()
    lease = controller.admit()
    raw = SimpleNamespace(encode=Mock(side_effect=ValueError('injetada')))
    encoder = BudgetedEncoder(raw, lease)
    frame = SimpleNamespace(pts=30, time_base=Fraction(1, 30))
    assert lease.begin_frame()
    assert encoder.encode(frame) == ([], 90000)
    raw.encode.assert_not_called()
    lease.end_frame()
    with pytest.raises(ValueError, match='injetada'):
        encoder.encode(frame)
    assert controller.snapshot()['inflight'] == 0
    assert controller.snapshot()['software_sessions'] == 1


def test_cleanup_proof_during_encode_retains_budget_until_frame_ends():
    controller = budget()
    lease = controller.admit()
    assert lease.begin_frame()
    assert lease.release() is False
    assert not lease.begin_frame()
    assert controller.snapshot()['sessions'] == 1
    lease.end_frame()
    assert controller.snapshot()['sessions'] == 0


@pytest.mark.asyncio
async def test_hub_denied_sixth_console_preserves_five_peers():
    from consoleagent.webrtc import WebRtcHub, WebRtcUnavailable
    controller = budget()
    hub = WebRtcHub(resource_budget=controller)
    for i in range(5):
        hub.peers[str(i)] = dict(session_id='s', resource_lease=controller.admit())
    previous = dict(hub.peers)
    hub._answer = AsyncMock()
    hub.close = AsyncMock()
    with pytest.raises(WebRtcUnavailable, match='session_limit'):
        await hub.answer('sixth', 's', {}, None)
    assert hub.peers == previous
    hub._answer.assert_not_awaited()
    hub.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_hub_failure_before_peer_attachment_returns_new_reservation():
    from consoleagent.webrtc import WebRtcHub
    controller = budget()
    hub = WebRtcHub(resource_budget=controller)
    hub._answer = AsyncMock(side_effect=ValueError('oferta injetada'))
    hub.close = AsyncMock()
    with pytest.raises(ValueError):
        await hub.answer('c', 's', {}, None)
    assert not hub.peers
    assert controller.snapshot()['sessions'] == 0
    hub.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_five_concurrent_reconnections_swap_without_extra_capacity(independent_nvenc):
    from consoleagent.webrtc import WebRtcHub
    controller = budget(total=Resources(5, 5, 500, 5))
    hub = WebRtcHub(resource_budget=controller, prefer_h264=True, video_h264_hardware='nvenc')
    old_leases = []
    for i in range(5):
        lease = controller.admit()
        old_leases.append(lease)
        hub.peers[str(i)] = dict(session_id='old', resource_lease=lease,
                                 pc=SimpleNamespace(close=AsyncMock()), video=None, audio=None)
    async def attach(console_id, session_id, *args, resource_lease, **kwargs):
        assert controller.snapshot()['sessions'] == 5
        assert controller.snapshot()['allocated'] == dict(cpu=5, encoder=5, memory=500, queues=5)
        hub.peers[console_id] = dict(session_id=session_id, resource_lease=resource_lease,
                                     pc=SimpleNamespace(close=AsyncMock()), video=None, audio=None)
        return {}, 'qa'
    hub._answer = attach
    await asyncio.gather(*(hub.answer(str(i), 'new', {}, None) for i in range(5)))
    assert all(hub.peers[str(i)]['resource_lease'] is not old_leases[i] for i in range(5))
    await asyncio.gather(*(hub.confirm_closed(str(i)) for i in range(5)))
    await asyncio.sleep(0)
    assert controller.snapshot()['sessions'] == 0


@pytest.mark.asyncio
async def test_hub_cancelled_negotiation_keeps_lease_until_peer_closes():
    from consoleagent.webrtc import WebRtcHub
    controller = budget()
    hub = WebRtcHub(resource_budget=controller)
    gate = asyncio.Event()
    pc = SimpleNamespace(close=AsyncMock(side_effect=gate.wait))
    async def fail(*args, resource_lease, **kwargs):
        hub.peers['c'] = dict(session_id='s', pc=pc, video=None, audio=None,
                              resource_lease=resource_lease)
        raise asyncio.CancelledError()
    hub._answer = fail
    with pytest.raises(asyncio.CancelledError):
        await hub.answer('c', 's', {}, None)
    assert controller.snapshot()['sessions'] == 1
    gate.set()
    await hub.confirm_closed('c', 's')
    await asyncio.sleep(0)  # callbacks de conclusão; sem espera real.
    assert controller.snapshot()['sessions'] == 0


@pytest.mark.asyncio
async def test_hub_failed_close_retains_lease():
    from consoleagent.webrtc import WebRtcHub
    controller = budget()
    hub = WebRtcHub(resource_budget=controller)
    pc = SimpleNamespace(close=AsyncMock(side_effect=ValueError('falha injetada')))
    hub.peers['c'] = dict(session_id='s', pc=pc, video=None, audio=None,
                          resource_lease=controller.admit())
    await hub.close('c')
    task = hub._closing['c'][0]['closing_task']
    with pytest.raises(ValueError):
        await task
    assert controller.snapshot()['sessions'] == 1
    assert hub._closing['c']


@pytest.mark.asyncio
async def test_transport_disposal_alone_does_not_release_encoder_budget(monkeypatch):
    from consoleagent.webrtc import WebRtcHub
    wait_for = asyncio.wait_for
    async def short_wait(awaitable, timeout):
        return await wait_for(awaitable, .01 if timeout == 5 else .08 if timeout == 20 else timeout)
    monkeypatch.setattr(asyncio, 'wait_for', short_wait)
    controller = budget()
    hub = WebRtcHub(resource_budget=controller)
    gate = asyncio.Event()
    transport = Mock(stop=AsyncMock(), transport=Mock(stop=AsyncMock()))
    pc = Mock(close=AsyncMock(side_effect=gate.wait), sctp=None)
    pc.getTransceivers.return_value = [SimpleNamespace(sender=SimpleNamespace(transport=transport),
                                                      receiver=SimpleNamespace(transport=transport))]
    entry = dict(session_id='s', pc=pc, video=None, audio=None, resource_lease=controller.admit())
    hub.peers['c'] = entry
    try:
        with pytest.raises(TimeoutError):
            await hub.confirm_closed('c')
        assert entry in hub._closing['c']
        assert not entry['peer_close_task'].done()
        assert controller.snapshot()['sessions'] == 1
    finally:
        gate.set()
        await hub.confirm_closed('c')
        await asyncio.sleep(0)
    assert not entry['peer_close_task'].cancelled()
    assert not hub._closing
    assert controller.snapshot()['sessions'] == 0


@pytest.mark.asyncio
async def test_cleanup_watchdog_marks_stalled_lease_without_premature_release():
    from consoleagent.webrtc import WebRtcHub
    controller = budget()
    hub = WebRtcHub(resource_budget=controller, resource_cleanup_timeout=.01)
    gate = asyncio.Event()
    pc = SimpleNamespace(close=AsyncMock(side_effect=gate.wait))
    hub.peers['c'] = dict(session_id='s', pc=pc, video=None, audio=None,
                          resource_lease=controller.admit())
    await hub.close('c')
    await asyncio.sleep(.02)
    assert controller.snapshot()['cleanup_pending'] == 1
    assert controller.snapshot()['sessions'] == 1
    assert controller.snapshot()['decisions']['cleanup_quarantined'] == 1
    gate.set()
    await hub.confirm_closed('c')
    await asyncio.sleep(0)
    assert controller.snapshot()['cleanup_pending'] == 0
    assert controller.snapshot()['sessions'] == 0


@pytest_asyncio.fixture
async def offline_ice(monkeypatch):
    """Peer aiortc real, sem iniciar ICE/DTLS/RTP nem encoder."""
    from aiortc import RTCIceGatherer, RTCPeerConnection
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', AsyncMock())
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', AsyncMock())
    gather = AsyncMock(side_effect=AssertionError('ICE real proibido'))
    datagram = AsyncMock(side_effect=AssertionError('Socket proibido'))
    monkeypatch.setattr(RTCIceGatherer, 'gather', gather)
    monkeypatch.setattr(asyncio.get_running_loop(), 'create_datagram_endpoint', datagram)
    encoder = Mock(side_effect=AssertionError('Encoder real proibido'))
    monkeypatch.setattr('consoleagent.video_encoder.encoder_for', encoder)
    yield
    gather.assert_not_called()
    datagram.assert_not_called()
    encoder.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('hardware,count', [(False, 1), (True, 1), (True, 5)])
async def test_real_hub_answer_reconnect_close_without_network_or_encoder(offline_ice, hardware, count, independent_nvenc):
    from aiortc import RTCConfiguration, RTCPeerConnection
    from consoleagent.webrtc import WebRtcHub
    controller = budget()
    hub = WebRtcHub(resource_budget=controller, audio=False, prefer_h264=hardware,
                    video_h264_hardware='nvenc' if hardware else None)
    browser = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    browser.addTransceiver('video', direction='recvonly')
    description = await browser.createOffer()
    offer = dict(type=description.type, sdp=description.sdp)
    link = SimpleNamespace(video_max_width=1280, video_fps=30, running=False, video_frame=lambda: None)
    try:
        for i in range(count):
            answer, _ = await hub.answer(str(i), 's', offer, link)
            assert answer['type'] == 'answer'
            sender = hub.peers[str(i)]['pc'].getSenders()[0]
            assert sender._RTCRtpSender__encoder is None
            assert sender._next_encoded_frame.__name__ == 'next_frame'
        previous = dict(hub.peers)
        assert controller.snapshot()['sessions'] == count
        assert controller.snapshot()['software_sessions'] == (0 if hardware else 1)
        await asyncio.gather(*(hub.answer(str(i), 's', offer, link) for i in range(count)))
        for key, old in previous.items():
            assert old['pc'].connectionState == 'closed'
            assert hub.peers[key]['resource_lease'] is not old['resource_lease']
        assert controller.snapshot()['sessions'] == count
    finally:
        await asyncio.gather(*(hub.confirm_closed(str(i)) for i in range(count)))
        await browser.close()
        await asyncio.sleep(0)
    assert controller.snapshot()['sessions'] == 0


@pytest.mark.asyncio
async def test_real_hub_refuses_missing_observer_and_releases_budget(offline_ice, monkeypatch):
    from aiortc import RTCConfiguration, RTCPeerConnection
    from consoleagent import webrtc
    controller = budget()
    hub = webrtc.WebRtcHub(resource_budget=controller, audio=False)
    browser = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    browser.addTransceiver('video', direction='recvonly')
    description = await browser.createOffer()
    observer = Mock(return_value=False)
    monkeypatch.setattr(webrtc, 'observe_sender', observer)
    link = SimpleNamespace(video_max_width=1280, video_fps=30, running=False, video_frame=lambda: None)
    try:
        with pytest.raises(webrtc.WebRtcUnavailable, match='Observador'):
            await hub.answer('c', 's', dict(type='offer', sdp=description.sdp), link)
        observer.assert_called_once()
    finally:
        await hub.confirm_closed('c')
        await browser.close()
        await asyncio.sleep(0)
    assert controller.snapshot()['sessions'] == 0
