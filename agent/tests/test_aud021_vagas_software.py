"""AUD-021: quem nasce codificando em software ocupa vaga do limite de fallback. Sem console nem placa."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from consoleagent import webrtc


def _link(**values):
    return NS(video_fps=30, video_max_width=1280, kind='direct', video_frame=lambda: None,
              audio_track=lambda: None, **values)


async def _offer(codec='video/VP8'):
    from aiortc import RTCPeerConnection, RTCRtpSender
    pc = RTCPeerConnection()
    transceiver = pc.addTransceiver('video', direction='recvonly')
    codecs = RTCRtpSender.getCapabilities('video').codecs
    transceiver.setCodecPreferences([c for c in codecs if c.mimeType.lower() == codec.lower()])
    await pc.setLocalDescription(await pc.createOffer())
    offer = {'type': 'offer', 'sdp': pc.localDescription.sdp}
    await pc.close()
    return offer


def _hub(**options):
    hub = webrtc.WebRtcHub(audio=False, video_h264_fallback_limit=1, **options)
    hub.ice = []
    return hub


async def _close_all(hub):
    for console_id in list(hub.peers):
        await hub.confirm_closed(console_id)


@pytest.mark.asyncio
async def test_second_software_session_is_refused_and_closing_frees_the_slot():
    hub, offer = _hub(), await _offer()
    try:
        await hub.answer('um', 's1', offer, _link())
        first = hub.peers['um']
        with pytest.raises(webrtc.N12HostCapacity) as refused:
            await hub.answer('dois', 's2', offer, _link())
        assert refused.value.code == 'n12_capacidade_host'  # a tela já mostra "o vídeo está ocupado"
        assert hub.peers['um'] is first and 'dois' not in hub.peers
        assert hub.fallback_slots.used == 1
        await hub.confirm_closed('um')
        assert hub.fallback_slots.used == 0
        await hub.answer('dois', 's2', offer, _link())
        assert hub.fallback_slots.used == 1
    finally:
        await _close_all(hub)
    assert hub.fallback_slots.used == 0


@pytest.mark.asyncio
async def test_reconnection_of_the_same_console_reuses_its_slot():
    hub, offer = _hub(), await _offer()
    try:
        await hub.answer('um', 's1', offer, _link())
        first = hub.peers['um']
        await hub.answer('um', 's1', offer, _link())
        assert hub.peers['um'] is not first and hub.fallback_slots.used == 1
    finally:
        await _close_all(hub)
    assert hub.fallback_slots.used == 0


@pytest.mark.asyncio
async def test_failed_negotiation_returns_the_slot():
    hub = _hub()
    with pytest.raises(Exception):
        await hub.answer('um', 's1', {'type': 'offer', 'sdp': 'invalida'}, _link())
    await hub.confirm_closed('um')  # o fechamento roda em segundo plano; a vaga volta quando ele termina
    assert hub.fallback_slots.used == 0 and not hub.peers


@pytest.mark.asyncio
async def test_hardware_negotiated_without_preference_releases_the_software_slot():
    hub, offer = _hub(video_h264_hardware='nvenc'), await _offer('video/H264')
    try:
        await hub.answer('um', 's1', offer, _link())
        assert hub.fallback_slots.used == 0
    finally:
        await _close_all(hub)


@pytest.mark.parametrize('options, link, reserved', [
    ({}, {}, 1),                                                       # sem placa configurada
    ({'video_h264_hardware': 'nvenc', 'prefer_h264': True}, {}, 0),    # placa: não usa vaga de software
    ({'video_h264_hardware': 'nvenc', 'prefer_h264': True}, {'video_max_width': 1920}, 1),  # ps5_h264
    ({'video_h264_hardware': 'nvenc'}, {'video_max_width': 1920}, 1),  # PS5 1080p em VP8
    ({'experimental_h264_passthrough': True}, {'encoded_video_track': lambda track: None}, 0),  # repasse
])
def test_only_paths_born_in_software_reserve(monkeypatch, options, link, reserved):
    from consoleagent import n12_slots
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', n12_slots.NvencSlots())
    hub = webrtc.WebRtcHub(**options)
    seen = []

    async def negotiate(console_id, session_id, offer, link_, on_input=None, **extra):
        seen.append(hub.fallback_slots.used)
        return {}, ''

    monkeypatch.setattr(hub, '_answer', negotiate)
    values = {'video_fps': 30, 'video_max_width': 1280} | link
    asyncio.run(hub.answer('um', 's1', {'sdp': '', 'type': 'offer'}, NS(**values)))
    assert seen == [reserved]
    assert hub.fallback_slots.used == 0  # nada ficou preso sem conexão
