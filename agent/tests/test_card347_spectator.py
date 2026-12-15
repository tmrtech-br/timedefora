"""Peer authority and useful rejection diagnostics, without console/network."""
from types import SimpleNamespace

import pytest

from consoleagent.spectators import ExistingVideoSource, PeerLease, SpectatorHub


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
