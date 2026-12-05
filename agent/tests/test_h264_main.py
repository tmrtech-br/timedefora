"""MEL-0089: negociação e mídia sintética sem ICE ou console."""
import asyncio
import copy
import sys
from pathlib import Path

import av
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection, RTCRtpSender
from aiortc.rtcrtpparameters import RTCRtpCodecParameters
from aiortc.sdp import SessionDescription, parse_h264_profile_level_id

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from consoleagent import video_encoder


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    import socket
    from types import FunctionType
    original = socket.socket
    # Windows usa loopback efêmero no self-pipe privado do asyncio. Permitir
    # somente esse par interno; qualquer bind/connect da aplicação falha.
    if hasattr(socket.socketpair, '__code__'):
        pair = socket.socketpair
        monkeypatch.setattr(socket, 'socketpair', FunctionType(pair.__code__,
            dict(pair.__globals__, socket=original), pair.__name__, pair.__defaults__))
    class OfflineSocket(original):
        def bind(self, *args, **kwargs):
            raise AssertionError('Teste offline tentou abrir porta')
        def connect(self, *args, **kwargs):
            raise AssertionError('Teste offline tentou conectar')
        def connect_ex(self, *args, **kwargs):
            raise AssertionError('Teste offline tentou conectar')
        def sendto(self, *args, **kwargs):
            raise AssertionError('Teste offline tentou enviar datagrama')
    monkeypatch.setattr(socket, 'socket', OfflineSocket)


def main_codec(profile='4d4028', mode='1', asymmetry='0'):
    return RTCRtpCodecParameters(mimeType='video/H264', clockRate=90000, payloadType=110,
        parameters={'profile-level-id': profile, 'packetization-mode': mode,
                    'level-asymmetry-allowed': asymmetry})


async def negotiate(enabled=True, profile='4d4028', mode='1', asymmetry='0', main_only=False):
    from consoleagent.h264_negotiation import enable_main_for_connection
    peer, local = RTCPeerConnection(RTCConfiguration(iceServers=[])), RTCPeerConnection(RTCConfiguration(iceServers=[]))
    try:
        peer.addTransceiver('video', direction='recvonly')
        offer = SessionDescription.parse((await peer.createOffer()).sdp)
        media = offer.media[0]
        media.rtp.codecs.insert(0, main_codec(profile, mode, asymmetry))
        media.fmt.insert(0, 110)
        if main_only:
            media.rtp.codecs = media.rtp.codecs[:1]
            media.fmt = [110]
        local.addTransceiver('video', direction='sendonly')
        if enabled:
            enable_main_for_connection(local, str(offer))
        from aiortc import RTCSessionDescription
        await local.setRemoteDescription(RTCSessionDescription(sdp=str(offer), type='offer'))
        return SessionDescription.parse((await local.createAnswer()).sdp).media[0]
    finally:
        await peer.close()
        await local.close()


@pytest.mark.parametrize('profile,asymmetry', [('4d4028', '0'), ('4d002a', '0'), ('4d001f', '1')])
def test_main_offer_is_preferred_per_connection(profile, asymmetry):
    before = copy.deepcopy(RTCRtpSender.getCapabilities('video'))
    media = asyncio.run(negotiate(profile=profile, asymmetry=asymmetry))
    codec = media.rtp.codecs[0]
    assert codec.payloadType == 110
    assert codec.parameters['profile-level-id'] == '4d4028'
    assert codec.parameters['packetization-mode'] == '1'
    assert RTCRtpSender.getCapabilities('video') == before
    normal = asyncio.run(negotiate(enabled=False))
    assert all(c.parameters.get('profile-level-id') != '4d4028' for c in normal.rtp.codecs)


@pytest.mark.parametrize('profile,mode,asymmetry', [
    ('4d001f', '1', '0'), ('4d4028', '0', '1'), ('640028', '1', '1'),
    ('420028', '1', '1'), ('000000', '1', '1')])
def test_incompatible_offer_keeps_current_codecs(profile, mode, asymmetry):
    media = asyncio.run(negotiate(profile=profile, mode=mode, asymmetry=asymmetry))
    normal = asyncio.run(negotiate(enabled=False, profile=profile, mode=mode, asymmetry=asymmetry))
    assert media.rtp.codecs == normal.rtp.codecs


def test_main_only_offer_is_accepted():
    media = asyncio.run(negotiate(main_only=True))
    assert media.port != 0
    assert media.rtp.codecs[0].parameters['profile-level-id'] == '4d4028'


def test_other_aiortc_version_keeps_current_negotiation(monkeypatch):
    import aiortc
    monkeypatch.setattr(aiortc, '__version__', 'unsupported')
    media = asyncio.run(negotiate())
    normal = asyncio.run(negotiate(enabled=False))
    assert media.rtp.codecs == normal.rtp.codecs


@pytest.mark.parametrize('preset', [None, 'ultrafast'])
def test_main_fallback_sps_matches_negotiation_and_forces_idr(preset):
    encoder = video_encoder.encoder_for(main_codec(), 6000, preset=preset,
                                      hardware='nvenc', experimental_main=True)
    frames = []
    for index in range(3):
        frame = av.VideoFrame(1280, 720, 'yuv420p')
        for index_plane, plane in enumerate(frame.planes):
            plane.update(bytes([64 if index_plane == 0 else 128]) * plane.buffer_size)
        frames.append(b''.join(b'\x00\x00\x01' + n for n in encoder._encode_frame(frame, index == 2)))
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    for data in (frames[0], frames[2]):
        units = list(EncodedH264Buffer.nal_units(data))
        assert {7, 8, 5}.issubset({kind for kind, _ in units})
        sps = next(unit for kind, unit in units if kind == 7)
        actual = sps[4:7].hex()
        profile, level = parse_h264_profile_level_id(actual)
        assert profile == parse_h264_profile_level_id('4d4028')[0]
        assert level.value <= 40
    decoder = av.CodecContext.create('h264', 'r')
    assert sum(len(decoder.decode(av.Packet(data))) for data in frames) == 3
    recovered = av.CodecContext.create('h264', 'r')
    assert len(recovered.decode(av.Packet(frames[2]))) == 1


def test_pli_requests_idr_and_recovers_with_parameters():
    from types import SimpleNamespace as NS
    from aiortc.rtp import RtcpPsfbPacket, RTCP_PSFB_PLI
    from consoleagent.webrtc import connect_passthrough_feedback
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    sps, pps = b'\x00\x00\x01\x67\x4d\x40\x28', b'\x00\x00\x01\x68\xce'
    idr, delta = b'\x00\x00\x01\x65\x88', b'\x00\x00\x01\x41\x11'
    requests = []
    buffer = EncodedH264Buffer()
    track = buffer.make_track(lambda: requests.append(1), NS(stop=lambda: None))
    track.configure_codec(main_codec())
    async def run():
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        try:
            sender = pc.addTrack(track)
            connect_passthrough_feedback(sender, track)
            assert buffer.push(sps + pps + idr)
            first = await track.recv()
            assert buffer.push(delta)
            await sender._handle_rtcp_packet(RtcpPsfbPacket(fmt=RTCP_PSFB_PLI, ssrc=2, media_ssrc=sender._ssrc))
            assert requests == [1]
            # Preserva a política da fila AV; a recuperação usa o próximo IDR.
            assert bytes(await track.recv()) == delta
            assert buffer.push(idr)
            recovered = await track.recv()
            assert bytes(recovered) == sps + pps + idr
            assert recovered.pts > first.pts
            assert not track.fallback
        finally:
            await pc.close()
    asyncio.run(run())


def test_main_sender_logs_active_then_encodes_fallback(caplog):
    import logging
    from types import SimpleNamespace as NS
    from consoleagent.media_telemetry import VideoTelemetry, observe_sender
    from consoleagent.webrtc import connect_passthrough_feedback
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    caplog.set_level(logging.INFO)
    async def decoded():
        frame = av.VideoFrame(64, 64, 'yuv420p')
        for plane in frame.planes:
            plane.update(bytes([128]) * plane.buffer_size)
        return frame
    buffer = EncodedH264Buffer()
    track = buffer.make_track(lambda: None, NS(recv=decoded, stop=lambda: None))
    sps = b'\x00\x00\x01\x67\x4d\x40\x28'
    pps, idr = b'\x00\x00\x01\x68\xce', b'\x00\x00\x01\x65\x88'
    async def run():
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        try:
            sender = pc.addTrack(track)
            metrics = VideoTelemetry()
            assert observe_sender(sender, metrics, lambda codec:
                video_encoder.encoder_for(codec, 6000, experimental_main=True))
            sent = []
            async def send(data):
                sent.append(data)
            sender.transport._send_rtp = send
            connect_passthrough_feedback(sender, track)
            assert buffer.push(sps + pps + idr)
            result = await sender._next_encoded_frame(main_codec(), track)
            assert result.payloads
            assert not track.fallback
            assert 'h264_repasse causa=ativo' not in caplog.text
            await sender.transport._send_rtp(b'\x80\x6e' + bytes(6) + sender._ssrc.to_bytes(4, 'big'))
            assert 'h264_repasse causa=ativo' in caplog.text
            # Guardar REMB força fallback: o mesmo sender e encoder passam de
            # pack(Packet) a encode(VideoFrame), sem trocar o codec negociado.
            import time
            track.recent_bytes.clear()
            track.recent_bytes.append((time.monotonic() - 1.1, 1_000_000))
            track.apply_bandwidth(1_000_000)
            assert not track.fallback
            await asyncio.sleep(.51)
            track.apply_bandwidth(1_000_000)
            assert track.fallback
            result = await sender._next_encoded_frame(main_codec(), track)
            assert result.payloads
            assert metrics.encoder == 'libx264'
            assert 'h264_repasse causa=banda' in caplog.text
        finally:
            await pc.close()
    asyncio.run(run())


@pytest.mark.parametrize('enabled,profile,expected,observed', [
    (True, '4d4028', '4d4028', True), (True, '4d001f', '42001f', True),
    (False, '4d4028', None, True), (True, '4d4028', '42001f', False)])
def test_hub_answer_offline(monkeypatch, caplog, enabled, profile, expected, observed):
    import logging
    from types import SimpleNamespace as NS
    from consoleagent.webrtc import WebRtcHub
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    caplog.set_level(logging.INFO)
    if not observed:
        from consoleagent import webrtc
        monkeypatch.setattr(webrtc, 'observe_sender', lambda *a, **kw: False)
    async def noop(*args):
        pass
    # Nenhuma coleta ICE, tentativa DTLS ou socket. Exercita o SDP real do hub.
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    buffer = EncodedH264Buffer()
    link = NS(running=True, video_fps=30, video_frame=lambda: None)
    link.encoded_video_track = lambda fallback: buffer.make_track(lambda: None, fallback)
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = WebRtcHub(ice_servers=[], audio=False, experimental_h264_passthrough=enabled)
        try:
            peer.addTransceiver('video', direction='recvonly')
            offer = SessionDescription.parse((await peer.createOffer()).sdp)
            offer.media[0].rtp.codecs.append(main_codec(profile))
            offer.media[0].fmt.append(110)
            answer, _ = await hub.answer('offline', 'offline', {'type': 'offer', 'sdp': str(offer)}, link)
            codec = SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0]
            assert codec.parameters.get('profile-level-id') == expected
            if not enabled:
                assert codec.mimeType.lower() == 'video/vp8'
            if enabled and expected != '4d4028':
                assert hub.peers['offline']['video'].fallback
                cause = 'oferta_main_incompativel' if observed else 'observador_indisponivel'
                assert f'h264_repasse causa={cause}' in caplog.text
            if not enabled:
                assert 'h264_repasse' not in caplog.text
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline', ()):
                await entry['closing_task']
            await peer.close()
    asyncio.run(run())
