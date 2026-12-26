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
