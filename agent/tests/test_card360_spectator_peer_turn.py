"""Per-peer TURN and private library logs, without network or console."""
import asyncio
import logging
import pytest
import aiortc
from consoleagent import spectators

@pytest.mark.asyncio
async def test_spectator_uses_ephemeral_servers_without_mutating_fallback(monkeypatch, caplog):
    fallback = [{'urls': 'stun:example.invalid:19302'}]
    relay = [{'urls': 'turn:example.invalid:3478?transport=udp', 'username': 'fake-user', 'credential': 'fake-password'}]
    hub = spectators.SpectatorHub(cpu=lambda: 0, ice_servers=fallback)
    seen = []
    def stop_at_creation(configuration):
        seen.append(configuration)
        logging.getLogger('aioice.turn').warning('fake-user fake-password')
        raise RuntimeError('stop before networking')
    monkeypatch.setattr(aiortc, 'RTCPeerConnection', stop_at_creation)
    with pytest.raises(RuntimeError, match='stop before networking'):
        await hub.answer(('c', 's', 0, 'g'),
            {'type': 'offer', 'sdp': 'v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n', 'ice_servers': relay},
            spectators.SyntheticSource(), lambda: True)
    for entry in hub.sources.values():
        entry['task'].cancel()
        await asyncio.gather(entry['task'], return_exceptions=True)
    assert seen[0].iceServers[0].urls == relay[0]['urls']
    assert seen[0].iceServers[0].credential == 'fake-password'
    assert hub.ice_servers == fallback
    assert 'fake-user' not in caplog.text and 'fake-password' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('ephemeral', [False, True])
async def test_ephemeral_metadata_does_not_reach_session_description(monkeypatch, ephemeral):
    real = aiortc.RTCPeerConnection
    browser = real(aiortc.RTCConfiguration(iceServers=[]))
    browser.addTransceiver('video', direction='recvonly')
    await browser.setLocalDescription(await browser.createOffer())
    seen = []
    def peer(configuration):
        seen.append(configuration)
        result = real(aiortc.RTCConfiguration(iceServers=[]))
        async def stop_before_gathering(description):
            assert result.remoteDescription.type == 'offer'
            raise RuntimeError('remote SDP accepted')
        result.setLocalDescription = stop_before_gathering
        return result
    monkeypatch.setattr(aiortc, 'RTCPeerConnection', peer)
    hub = spectators.SpectatorHub(cpu=lambda: 0)
    try:
        with pytest.raises(RuntimeError, match='remote SDP accepted'):
            await hub.answer(('c', 's', 0, 'grant'),
                {'type': 'offer', 'sdp': browser.localDescription.sdp,
                 **({'ice_servers': [{'urls': 'turn:example.invalid:3478', 'username': 'fake-user', 'credential': 'fake-password'}]} if ephemeral else {})},
                spectators.SyntheticSource(), lambda: True)
        if ephemeral:
            assert seen[0].iceServers[0].credential == 'fake-password'
        else:
            assert seen[0].iceServers == []  # New agent also accepts legacy backend descriptions.
    finally:
        await hub.stop()
        await browser.close()
