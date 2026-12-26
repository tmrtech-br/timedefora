"""Card 449: 60 FPS desligado por padrão no painel; ligado, só com sobra de pontos."""
import asyncio
from types import SimpleNamespace

import pytest


def _hub_and_slots(monkeypatch, occupied=0):
    from consoleagent import n12_slots, webrtc
    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    held = [slots.try_acquire(30) for _ in range(occupied)]
    hub = webrtc.WebRtcHub(prefer_h264=True, video_h264_hardware='nvenc')
    return hub, slots, held


def _admit(hub, monkeypatch, fps=60):
    received = []

    async def negotiate(*args, **kwargs):
        received.append(kwargs['legacy_slot'])
        hub.peers['c'] = {'session_id': 's', 'n12_slot': kwargs['legacy_slot']}
        return {}, 'ok'

    monkeypatch.setattr(hub, '_answer', negotiate)
    asyncio.run(hub.answer('c', 's', {'type': 'offer'}, SimpleNamespace(video_fps=fps)))
    return received[0]


def test_60_is_off_by_default_and_never_reserved(monkeypatch):
    hub, slots, _ = _hub_and_slots(monkeypatch)
    assert hub.video_60fps_enabled is False
    _admit(hub, monkeypatch)
    assert slots.used() == 1


@pytest.mark.parametrize('occupied,used', [(0, 2), (3, 4)])
def test_60_enabled_only_uses_spare_points(monkeypatch, occupied, used):
    hub, slots, _ = _hub_and_slots(monkeypatch, occupied)
    hub.set_video_60fps(True)
    _admit(hub, monkeypatch)
    assert slots.used() == used


def _live_session(hub, slots, *, can60=True, fps=30, controller=None):
    lease = slots.try_acquire(60 if fps == 60 else 30)
    track = SimpleNamespace(frame_rate=fps)
    hub.peers['c'] = {'session_id': 's', 'n12_slot': lease,
                      'fps_output': {'track': track, 'can60': can60, 'controller': controller}}
    return track, lease


def test_toggle_on_live_60_source_waits_for_spare_and_toggle_off_keeps_point_until_encoder_reopens(monkeypatch):
    from consoleagent import video_encoder
    hub, slots, held = _hub_and_slots(monkeypatch, occupied=3)
    track, lease = _live_session(hub, slots)
    hub.set_video_60fps(True)
    assert track.frame_rate == 30 and slots.used() == 4  # sem sobra: segue em 30
    held.pop().release()
    hub.set_video_60fps(True)  # a próxima consulta de status repete o parâmetro
    assert track.frame_rate == 60 and slots.used() == 4

    encoder = video_encoder.HardwareH264(6000, None, 'nvenc')
    encoder.frame_rate_source = lambda: track.frame_rate
    encoder.n12_preallocated_slot = lease
    monkeypatch.setattr(encoder, '_open_hardware', lambda frame, bitrate: object())
    encoder._open(None, 1_000_000)
    hub.set_video_60fps(False)
    assert track.frame_rate == 30 and slots.used() == 4  # o encoder a 60 ainda está aberto
    encoder._pending_recreation_reason = 'framerate'
    encoder.reset()
    encoder._open(None, 1_000_000)
    assert slots.used() == 3
    encoder.close_fallback()
    lease.release()


def test_toggle_never_raises_a_session_whose_source_or_codec_cannot_do_60(monkeypatch):
    hub, slots, _ = _hub_and_slots(monkeypatch)
    track, _lease = _live_session(hub, slots, can60=False)
    hub.set_video_60fps(True)
    assert track.frame_rate == 30 and slots.used() == 1


def test_adaptive_controller_cannot_go_up_while_panel_is_off(monkeypatch):
    from consoleagent import webrtc
    hub, slots, _ = _hub_and_slots(monkeypatch)
    lease = slots.try_acquire(30)
    denied = []
    controller = SimpleNamespace(fps=30, reason='x', switches=0, on_remb=lambda bps: 60,
                                 deny_up=lambda: denied.append(True))

    async def original(packet):
        pass

    sender = SimpleNamespace(_ssrc=7, _handle_rtcp_packet=original)
    track = SimpleNamespace(frame_rate=30)
    webrtc.attach_fps_adapter(sender, track, controller, entry={'n12_slot': lease},
                              allowed=lambda: hub.video_60fps_enabled)
    from aiortc import rtp
    packet = rtp.RtcpPsfbPacket(fmt=rtp.RTCP_PSFB_APP, ssrc=1, media_ssrc=0, fci=rtp.pack_remb_fci(9_000_000, [7]))
    asyncio.run(sender._handle_rtcp_packet(packet))
    assert track.frame_rate == 30 and denied == [True] and slots.used() == 1


@pytest.mark.parametrize('body,expected', [(True, True), (False, False), ('sim', False)])
def test_server_applies_panel_value_from_authenticated_requests(body, expected):
    from consoleagent.server import apply_video_60fps
    calls = []
    apply_video_60fps(SimpleNamespace(set_video_60fps=calls.append), {'video_60fps': body})
    assert calls == [expected]
    apply_video_60fps(SimpleNamespace(set_video_60fps=calls.append), {})
    assert len(calls) == 1  # backend antigo: nada muda


async def _n12_session(monkeypatch, panel=True, *, sps=b'\x00\x00\x00\x01\x67\x4d\x40\x1f', cpu=10,
                       before_answer=None):
    """Negociação N12 real (PS5 padrão), sem rede nem placa."""
    from unittest.mock import AsyncMock
    import av
    from aiortc import RTCConfiguration, RTCPeerConnection
    from aiortc.sdp import SessionDescription
    from consoleagent import n12_slots, video_quality, webrtc
    from consoleagent.config import N12Config
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    from test_h264_main import main_codec

    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', AsyncMock())
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', AsyncMock())
    monkeypatch.setattr(webrtc, '_n12_cpu_sample', lambda: (cpu, webrtc.time.monotonic()))
    monkeypatch.setattr(video_quality, 'sample_gpu', lambda: {'nvenc_pct': 10})
    buffer = EncodedH264Buffer()
    if sps:
        buffer._parameters[7] = sps
    frame = av.VideoFrame(16, 16, 'yuv420p')
    link = SimpleNamespace(running=True, video_fps=60, video_max_width=1280, video_frame=lambda: frame,
                           receiver=SimpleNamespace(encoded=buffer, _session=SimpleNamespace(codec='h264')),
                           n12_auto_video=N12Config(enabled=True))
    link.encoded_video_track = lambda fallback: buffer.make_track(lambda: None, fallback)
    browser = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    hub = webrtc.WebRtcHub(audio=False)
    hub.set_video_60fps(panel)
    browser.addTransceiver('video', direction='recvonly')
    offer = SessionDescription.parse((await browser.createOffer()).sdp)
    offer.media[0].rtp.codecs = [main_codec()]
    offer.media[0].fmt = [110]
    if before_answer:
        before_answer(hub, slots)
    await hub.answer('console', 'sid-000001', {'type': 'offer', 'sdp': str(offer)}, link)
    entry = hub.peers['console']

    async def close():
        await hub.confirm_closed('console')
        await browser.close()

    return hub, slots, entry, close


def test_n12_session_keeps_60_across_status_polls(monkeypatch):
    async def run():
        hub, slots, entry, close = await _n12_session(monkeypatch)
        try:
            entry['video'].use_fallback('codec_incompativel', block_direct=True)
            track = entry['fps_output']['track']
            assert (track.frame_rate, slots.used()) == (60, 2)
            hub.set_video_60fps(True)  # consulta de status com o painel ligado
            assert (track.frame_rate, slots.used()) == (60, 2)
        finally:
            await close()

    asyncio.run(run())


@pytest.mark.parametrize('toggle_after_fallback', [False, True])
def test_panel_off_on_n12_session_reserves_only_the_30_fps_point(monkeypatch, toggle_after_fallback):
    async def run():
        hub, slots, entry, close = await _n12_session(monkeypatch)
        try:
            track = entry['fps_output']['track']
            if toggle_after_fallback:
                entry['video'].use_fallback('teto')
                assert slots.used() == 2
            hub.set_video_60fps(False)
            if not toggle_after_fallback:
                entry['video'].use_fallback('teto')
            assert (track.frame_rate, slots.used()) == (30, 1)
            hub.set_video_60fps(False)  # a consulta seguinte não muda nada
            assert (track.frame_rate, slots.used()) == (30, 1)
            hub.set_video_60fps(True)  # religado com sobra: volta a 60
            assert (track.frame_rate, slots.used()) == (60, 2)
        finally:
            await close()

    asyncio.run(run())


def _sixty_peer(hub, slots, console):
    """Outra sessão no ar a 60 FPS, ocupando dois pontos."""
    track = SimpleNamespace(frame_rate=60)
    hub.peers[console] = {'session_id': console, 'n12_slot': slots.try_acquire(60),
                          'fps_output': {'track': track, 'can60': True, 'controller': None, 'n12': None}}
    return track


def test_full_card_lowers_60_sessions_to_30_before_refusing(monkeypatch):
    from consoleagent import webrtc
    hub, slots, _ = _hub_and_slots(monkeypatch)
    hub.set_video_60fps(True)

    async def negotiate(console_id, *args, **kwargs):
        rate = 60 if kwargs['legacy_slot']._cost == 2 else 30
        hub.peers[console_id] = {'session_id': console_id, 'n12_slot': kwargs['legacy_slot'],
                                 'fps_output': {'track': SimpleNamespace(frame_rate=rate), 'can60': True,
                                                'controller': None, 'n12': None}}
        return {}, 'ok'

    monkeypatch.setattr(hub, '_answer', negotiate)
    for console in ('c1', 'c2', 'c3', 'c4'):
        asyncio.run(hub.answer(console, console, {'type': 'offer'}, SimpleNamespace(video_fps=60)))
    assert slots.used() == 4
    assert [hub.peers[c]['fps_output']['track'].frame_rate for c in ('c1', 'c2', 'c3', 'c4')] == [30] * 4
    with pytest.raises(webrtc.N12HostCapacity):  # sem ninguém a 60 para rebaixar, recusa como antes
        asyncio.run(hub.answer('c5', 'c5', {'type': 'offer'}, SimpleNamespace(video_fps=60)))
    hub.set_video_60fps(True)  # sem sobra de verdade ninguém volta a 60
    assert slots.used() == 4
    assert [e['fps_output']['track'].frame_rate for e in hub.peers.values()] == [30] * 4


def test_direct_fallback_on_full_card_lowers_a_60_session(monkeypatch):
    async def run():
        hub, slots, entry, close = await _n12_session(monkeypatch)
        try:
            first, second = _sixty_peer(hub, slots, 'b'), _sixty_peer(hub, slots, 'c')
            entry['video'].use_fallback('codec_incompativel', block_direct=True)
            assert entry['video'].fallback and slots.used() == 4
            assert sorted((first.frame_rate, second.frame_rate)) == [30, 60]
            assert not entry.get('capacity_blocked')
        finally:
            for console in ('b', 'c'):
                hub.peers.pop(console, None)
            await close()

    asyncio.run(run())


def test_incompatible_n12_entry_on_full_card_lowers_a_60_session(monkeypatch):
    async def run():
        others = {}

        def fill(hub, slots):
            others.update({c: _sixty_peer(hub, slots, c) for c in ('b', 'c')})

        hub, slots, entry, close = await _n12_session(monkeypatch, sps=None, cpu=95, before_answer=fill)
        try:
            assert entry['n12_slot'] is not None and slots.used() == 4
            assert sorted(t.frame_rate for t in others.values()) == [30, 60]
        finally:
            for console in ('b', 'c'):
                hub.peers.pop(console, None)
            await close()

    asyncio.run(run())


def test_session_still_negotiating_is_also_lowered(monkeypatch):
    """Dois jogadores entrando juntos: quem ainda negocia a 60 devolve o ponto e termina em 30."""
    async def run():
        from unittest.mock import AsyncMock
        import av
        from aiortc import RTCConfiguration, RTCPeerConnection
        from consoleagent import n12_slots, webrtc

        slots = n12_slots.NvencSlots()
        monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
        monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', AsyncMock())
        monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', AsyncMock())
        hub = webrtc.WebRtcHub(audio=False, prefer_h264=True, video_h264_hardware='nvenc')
        hub.set_video_60fps(True)
        frame = av.VideoFrame(16, 16, 'yuv420p')
        link = SimpleNamespace(running=True, video_fps=60, video_max_width=1280, video_frame=lambda: frame)
        browser = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        browser.addTransceiver('video', direction='recvonly')
        offer = await browser.createOffer()
        original = RTCPeerConnection.createAnswer
        others = []

        async def other_player_arrives(pc):
            others.extend((slots.try_acquire(30), slots.try_acquire(30)))
            assert slots.used() == 4 and hub._make_room()
            return await original(pc)

        monkeypatch.setattr(RTCPeerConnection, 'createAnswer', other_player_arrives)
        await hub.answer('c', 's', {'type': 'offer', 'sdp': offer.sdp}, link)
        entry = hub.peers['c']
        assert (entry['fps_output']['track'].frame_rate, slots.used()) == (30, 3)
        await hub.confirm_closed('c')
        await browser.close()

    asyncio.run(run())
