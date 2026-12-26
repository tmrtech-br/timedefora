"""Card 449, correções do parecer RV802 (M2 e M3), com o limite real de 4 pontos NVENC."""
import asyncio
from types import SimpleNamespace

import pytest


class _Codec:
    def __init__(self, encoder, bitrate):
        self.framerate, self.bit_rate = encoder._frame_rate(), bitrate
        self.width, self.height, self.pix_fmt = 16, 16, 'yuv420p'

    def encode(self, frame):
        return []


def _adaptive_session(monkeypatch):
    """Sessão que entrou com 1 ponto, com o adaptador de FPS ligado e NVENC simulado."""
    import av

    from consoleagent import n12_slots, video_encoder
    from consoleagent.webrtc import attach_fps_adapter

    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    lease = slots.try_acquire(30)
    entry = {'n12_slot': lease}
    track = SimpleNamespace(frame_rate=30)
    encoder = video_encoder.HardwareH264(6000, None, 'nvenc')
    encoder.frame_rate_source = lambda: track.frame_rate
    encoder.n12_preallocated_slot = lease
    monkeypatch.setattr(encoder, '_open_hardware', lambda frame, bitrate: _Codec(encoder, bitrate))
    wanted = []
    controller = SimpleNamespace(fps=30, reason='teste', switches=0, denied=0)
    controller.on_remb = lambda bps: wanted.pop(0) if wanted else None

    def deny_up():
        controller.denied += 1

    controller.deny_up = deny_up

    async def original(packet):
        pass

    sender = SimpleNamespace(_ssrc=7, _handle_rtcp_packet=original)
    attach_fps_adapter(sender, track, controller, entry=entry)

    def switch(fps):
        from aiortc import rtp
        wanted.append(fps)
        packet = rtp.RtcpPsfbPacket(fmt=rtp.RTCP_PSFB_APP, ssrc=1, media_ssrc=0,
                                    fci=rtp.pack_remb_fci(9_000_000, [7]))
        asyncio.run(sender._handle_rtcp_packet(packet))

    def encode():
        frame = av.VideoFrame(16, 16, 'yuv420p')
        encoder._opened_at = 0  # o encoder real só reabre 2 s depois da abertura anterior
        list(encoder._encode_frame(frame, False))

    return slots, track, encoder, controller, switch, encode, lease


def test_m3_full_pc_stays_at_30_on_nvenc(monkeypatch):
    slots, track, encoder, controller, switch, encode, lease = _adaptive_session(monkeypatch)
    encode()
    others = [slots.try_acquire(30) for _ in range(3)]
    switch(60)
    encode()
    assert track.frame_rate == 30 and controller.denied == 1
    assert encoder.hardware == 'nvenc' and slots.used() == 4
    for other in others:
        other.release()
    switch(60)
    encode()
    assert track.frame_rate == 60 and encoder.hardware == 'nvenc' and slots.used() == 2
    encoder.close_fallback()
    lease.release()
    assert slots.used() == 0


def test_m3_extra_point_is_reserved_before_going_up_and_returned_going_down(monkeypatch):
    slots, track, encoder, controller, switch, encode, lease = _adaptive_session(monkeypatch)
    encode()
    switch(60)
    assert slots.used() == 2  # reservado antes de o encoder reabrir
    encode()
    assert encoder.codec.framerate == 60 and slots.used() == 2
    switch(30)
    assert slots.used() == 1
    encode()
    assert encoder.codec.framerate == 30 and encoder.hardware == 'nvenc' and slots.used() == 1
    encoder.close_fallback()
    lease.release()
    assert slots.used() == 0


def test_m3_attach_returns_extra_point_taken_at_admission(monkeypatch):
    from consoleagent import n12_slots
    from consoleagent.webrtc import attach_fps_adapter
    slots = n12_slots.NvencSlots()
    lease = slots.try_acquire(60)

    async def original(packet):
        pass

    attach_fps_adapter(SimpleNamespace(_ssrc=7, _handle_rtcp_packet=original),
                       SimpleNamespace(frame_rate=60), SimpleNamespace(fps=30), entry={'n12_slot': lease})
    assert slots.used() == 1


def test_m3_denied_rise_keeps_controller_at_30():
    from consoleagent.fps_adapter import FpsController
    now = [0.0]
    controller = FpsController(now=lambda: now[0])
    while controller.fps == 30:
        now[0] += 1
        controller.on_remb(9_000_000)
    controller.deny_up()
    assert controller.fps == 30 and controller.switches == 0 and controller.reason == 'sem_vaga'
    assert controller.on_remb(9_000_000) is None  # espera o período normal antes de tentar de novo


def test_m2_network_drop_is_detected_within_20_seconds():
    import aioice.ice

    from consoleagent.webrtc import _require
    _require()  # aplica o ajuste, como antes de abrir qualquer vídeo

    worst = aioice.ice.CONSENT_FAILURES * (aioice.ice.CONSENT_INTERVAL * 1.2 + aioice.ice.stun.RETRY_RTO)
    assert worst <= 20


def _full_pc_with_previous_connection(monkeypatch):
    """PC cheio (4 pontos), um deles da conexão anterior do próprio console."""
    from consoleagent import n12_slots, webrtc

    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    others = [slots.try_acquire(30) for _ in range(3)]
    hub = webrtc.WebRtcHub(prefer_h264=True, video_h264_hardware='nvenc')
    received = []

    async def negotiate(*args, **kwargs):
        received.append(kwargs['legacy_slot'])
        hub.peers['console'] = {'session_id': 's', 'video': None, 'audio': None, 'n12_slot': kwargs['legacy_slot']}
        return {}, 'ok'

    monkeypatch.setattr(hub, '_answer', negotiate)

    class Peer:
        async def close(self):
            await asyncio.sleep(.05)

    hub.peers['console'] = {'session_id': 's', 'video': None, 'audio': None, 'pc': Peer(),
                            'n12_slot': slots.try_acquire(30)}
    return slots, hub, others, received


@pytest.mark.parametrize('already_closing', [False, True])
def test_m2_reconnect_with_full_pc_reuses_own_point(monkeypatch, already_closing):
    slots, hub, others, received = _full_pc_with_previous_connection(monkeypatch)

    async def scenario():
        if already_closing:
            await hub.close('console')  # queda já detectada, fechamento ainda em curso
        return await hub.answer('console', 's', {'type': 'offer'}, SimpleNamespace(video_fps=30))

    assert asyncio.run(scenario()) == ({}, 'ok')
    assert len(received) == 1 and slots.used() == 4


def test_m2_other_console_is_still_refused_and_nobody_is_closed(monkeypatch):
    from consoleagent import webrtc
    slots, hub, others, received = _full_pc_with_previous_connection(monkeypatch)
    previous = hub.peers['console']
    with pytest.raises(webrtc.N12HostCapacity):
        asyncio.run(hub.answer('outro', 's2', {'type': 'offer'}, SimpleNamespace(video_fps=30)))
    assert hub.peers['console'] is previous and not received and slots.used() == 4
