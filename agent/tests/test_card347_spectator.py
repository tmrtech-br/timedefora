"""Peer authority and useful rejection diagnostics, without console/network."""
from types import SimpleNamespace

import pytest

from consoleagent.spectators import ExistingVideoSource, PeerLease, SpectatorHub, candidate_types


@pytest.mark.asyncio
async def test_live_source_cannot_bind_to_a_different_authority_generation(caplog):
    runtime = SimpleNamespace(link=SimpleNamespace(raw_remote_play_video=True),
        session_id='s', video_generation=2, _target=SimpleNamespace(platform='PS5'),
        cfg=SimpleNamespace(screen_guard_enabled=False), spectator_requires_screen_guard=False,
        spectator_screen_gate=SimpleNamespace(epoch=0), spectator_overlay_gate=SimpleNamespace(epoch=0),
        media_allowed=lambda *args: True)
    source = ExistingVideoSource(runtime, 's')
    hub = SpectatorHub(cpu=lambda: 0)
    with pytest.raises(PermissionError):
        await hub.answer(('c', 's', 1, 'grant'),
            {'type': 'offer', 'sdp': 'v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n'},
            source, lambda: True)
    assert not hub.peers and not hub.sources
    assert 'geracao_divergente' in caplog.text


def test_expired_peer_is_diagnosed_and_never_resurrected(caplog):
    now = [0.]
    hub = SpectatorHub(cpu=lambda: 0, clock=lambda: now[0])
    binding = ('c', 's', 1, 'grant')
    lease = PeerLease(clock=lambda: now[0])
    hub.peers[binding] = {'answer_ready': True, 'lease': lease}
    hub.renew(binding, 2)
    now[0] = 2.001
    with pytest.raises(PermissionError):
        hub.renew(binding, 2)
    assert 'lease_expirada' in caplog.text
    assert not lease.media_allowed()


def test_candidate_types_reports_only_kinds_never_addresses():
    sdp = ('v=0\r\na=candidate:1 1 udp 2130706431 192.168.0.9 5000 typ host\r\n'
           'a=candidate:2 1 udp 1694498815 203.0.113.7 5000 typ srflx raddr 0.0.0.0 rport 0\r\n'
           'a=candidate:3 1 udp 2130706431 abc.local 5000 typ host\r\n')
    result = candidate_types(SimpleNamespace(sdp=sdp))
    assert result == {'host': 1, 'srflx': 1, 'mdns': 1}
    assert candidate_types(None) == {}


@pytest.mark.asyncio
async def test_peer_is_created_with_configured_static_ice_servers(caplog):
    """Card #357: espectador não pode mais criar o peer com iceServers=[]."""
    import logging
    import consoleagent.spectators as mod
    from aiortc import RTCPeerConnection
    from consoleagent.spectators import SyntheticSource
    seen = []
    real = RTCPeerConnection
    def spy(configuration=None):
        seen.append(configuration)
        return real(configuration)
    servers = [{'urls': 'stun:stun.example.invalid:19302'}]
    hub = SpectatorHub(cpu=lambda: 0, ice_servers=servers)
    offer = real()
    offer.addTransceiver('video', direction='recvonly')
    await offer.setLocalDescription(await offer.createOffer())
    import aiortc
    original = aiortc.RTCPeerConnection
    aiortc.RTCPeerConnection = spy
    caplog.set_level(logging.INFO, logger='consoleagent.spectators')
    try:
        answer = await hub.answer(('c', 's', 0, 'g'), {'type': 'offer', 'sdp': offer.localDescription.sdp},
                                  SyntheticSource(), lambda: True)
    finally:
        aiortc.RTCPeerConnection = original
        await hub.stop()
        await offer.close()
    assert answer['type'] == 'answer'
    assert [s.urls for s in seen[0].iceServers] == ['stun:stun.example.invalid:19302']
    assert 'espectador_resposta_pronta' in caplog.text and 'stun_turn=1' in caplog.text
    assert 'conexao=' in caplog.text and 'ice=' in caplog.text
    assert SpectatorHub(cpu=lambda: 0).ice_servers == []
