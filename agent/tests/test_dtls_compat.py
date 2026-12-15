"""Card #341: handshake e vídeo reais, sem Sony, navegador ou servidor externo."""
import asyncio
import re

import pytest
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription, VideoStreamTrack

from consoleagent.webrtc import _require


def test_context_limit_preserves_factory_and_is_idempotent(monkeypatch):
    from unittest.mock import Mock
    from aiortc.rtcdtlstransport import RTCCertificate
    from consoleagent.dtls_compat import ensure_dtls12

    context = Mock()
    factory = Mock(return_value=context)
    monkeypatch.setattr(RTCCertificate, '_create_ssl_context', factory)
    ensure_dtls12()
    installed = RTCCertificate._create_ssl_context
    ensure_dtls12()
    assert RTCCertificate._create_ssl_context is installed
    certificate, profiles = object(), object()
    assert installed(certificate, profiles) is context
    factory.assert_called_once_with(certificate, profiles)
    context.set_max_proto_version.assert_called_once_with(0xFEFD)
    # O adaptador só limita versão: nenhuma alteração de verify/certificado/SRTP.
    assert context.method_calls == [('set_max_proto_version', (0xFEFD,), {})]


def test_unaudited_version_fails_closed(monkeypatch):
    import aiortc
    from consoleagent.dtls_compat import ensure_dtls12

    monkeypatch.setattr(aiortc, '__version__', '1.17.1')
    with pytest.raises(RuntimeError, match='exige aiortc 1.17.0'):
        ensure_dtls12()


def test_context_keeps_peer_certificate_verification():
    from OpenSSL import SSL
    from aiortc.rtcdtlstransport import RTCCertificate, SRTP_PROFILES

    _require()
    context = RTCCertificate.generateCertificate()._create_ssl_context(SRTP_PROFILES)
    assert context.get_verify_mode() == SSL.VERIFY_PEER | SSL.VERIFY_FAIL_IF_NO_PEER_CERT


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid_fingerprint', [False, True])
async def test_local_video_completes_dtls12_and_receives_frame(invalid_fingerprint):
    _require()  # Mesmo ponto de inicialização usado antes de criar o peer do agente.
    sender, receiver = [RTCPeerConnection(RTCConfiguration(iceServers=[])) for _ in range(2)]
    sender.addTrack(VideoStreamTrack())
    readers = []
    frame_received = asyncio.get_running_loop().create_future()
    rejected = asyncio.get_running_loop().create_future()

    @sender.on('connectionstatechange')
    def on_state():
        if sender.connectionState == 'failed' and not rejected.done():
            rejected.set_result(None)

    @receiver.on('track')
    def on_track(track):
        async def read():
            frame = await track.recv()
            if not frame_received.done():
                frame_received.set_result(frame)
        readers.append(asyncio.create_task(read()))

    try:
        await sender.setLocalDescription(await sender.createOffer())
        await receiver.setRemoteDescription(sender.localDescription)
        await receiver.setLocalDescription(await receiver.createAnswer())
        answer = receiver.localDescription
        if invalid_fingerprint:
            # Altera apenas um dígito de cada fingerprint anunciado; certificados
            # e handshake continuam reais, mas a identidade deve ser rejeitada.
            sdp = re.sub(r'(a=fingerprint:\S+ )([0-9A-Fa-f])',
                         lambda m: m[1] + ('1' if m[2] == '0' else '0'), answer.sdp)
            assert sdp != answer.sdp
            answer = RTCSessionDescription(sdp=sdp, type=answer.type)
        await sender.setRemoteDescription(answer)
        if invalid_fingerprint:
            await asyncio.wait_for(rejected, 12)
            assert sender.getTransceivers()[0].sender.transport.state == 'failed'
            assert not frame_received.done()
            return
        frame = await asyncio.wait_for(frame_received, 12)
        assert (frame.width, frame.height) == (640, 480)
        for peer in (sender, receiver):
            transport = peer.getTransceivers()[0].sender.transport
            assert peer.connectionState == 'connected'
            assert transport.state == 'connected'
            assert transport._ssl.get_protocol_version_name() == 'DTLSv1.2'
    finally:
        await asyncio.gather(sender.close(), receiver.close())
        for task in readers:
            task.cancel()
        await asyncio.gather(*readers, return_exceptions=True)


@pytest.mark.asyncio
async def test_spectator_initializes_dtls_before_its_first_peer(monkeypatch):
    import inspect
    import aiortc
    from aiortc.rtcdtlstransport import RTCCertificate
    from consoleagent.spectators import SpectatorHub, SyntheticSource

    # Simula processo novo: nenhum peer do jogador instalou o adaptador global.
    monkeypatch.setattr(RTCCertificate, '_create_ssl_context',
                        inspect.unwrap(RTCCertificate._create_ssl_context))
    monkeypatch.setattr('aioice.ice.get_host_addresses', lambda **kwargs: ['127.0.0.1'])
    client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    client.addTransceiver('video', direction='recvonly')
    initialized = []
    def create_peer(*args, **kwargs):
        initialized.append(getattr(RTCCertificate._create_ssl_context, '_locaplay_dtls12', False))
        return RTCPeerConnection(*args, **kwargs)
    monkeypatch.setattr(aiortc, 'RTCPeerConnection', create_peer)
    hub = SpectatorHub(cpu=lambda: 0)
    binding = ('console', 'session', 1, 'spectator')
    got = asyncio.get_running_loop().create_future()
    readers = []

    @client.on('track')
    def on_track(track):
        async def read():
            frame = await track.recv()
            if not got.done():
                got.set_result(frame)
        readers.append(asyncio.create_task(read()))

    try:
        await client.setLocalDescription(await client.createOffer())
        answer = await hub.answer(binding, {'type': 'offer', 'sdp': client.localDescription.sdp},
                                  SyntheticSource(), lambda: True)
        assert initialized == [True]  # Deve estar aplicado antes do construtor.
        await client.setRemoteDescription(RTCSessionDescription(**answer))
        hub.renew(binding, 2)
        frame = await asyncio.wait_for(got, 5)
        assert (frame.width, frame.height) == (320, 180)
        transport = hub.peers[binding]['pc'].getTransceivers()[0].sender.transport
        assert transport.state == 'connected'
        assert transport._ssl.get_protocol_version_name() == 'DTLSv1.2'
    finally:
        await hub.stop()
        await client.close()
        for task in readers:
            task.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
