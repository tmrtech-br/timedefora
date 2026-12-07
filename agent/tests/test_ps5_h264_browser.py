"""SDP e codificacao reais, exclusivamente offline e com quadros sinteticos."""
import asyncio
from fractions import Fraction
from types import SimpleNamespace as NS

import av
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection
from aiortc.sdp import SessionDescription, parse_h264_profile_level_id
from test_h264_main import no_network, main_codec
from consoleagent.webrtc import WebRtcHub
from consoleagent.video_encoder import encoder_for


@pytest.mark.parametrize('profile,asymmetry,prefer,width,mime', [
    ('4d4028', '0', True, 1920, 'video/h264'),
    ('42e028', '0', True, 1920, 'video/h264'),
    ('420028', '0', True, 1920, 'video/h264'),
    ('4d001f', '1', True, 1920, 'video/h264'),
    ('4d001f', '0', True, 1280, 'video/h264'),
    ('42e01f', '0', True, 1280, 'video/h264'),
    ('640028', '0', True, 1280, 'video/h264'),
    ('4d4028', '0', False, 1920, 'video/vp8'),
])
def test_ps5_browser_negotiated_resolution(monkeypatch, profile, asymmetry, prefer, width, mime):
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = WebRtcHub(audio=False, prefer_h264=prefer, video_h264_preset='ultrafast', max_kbps=6000,
                         experimental_h264_passthrough=prefer)
        frame = av.VideoFrame(1920, 1080, 'yuv420p')
        for plane in frame.planes:
            plane.update(bytes([128]) * plane.buffer_size)
        link = NS(running=True, video_fps=30, video_max_width=1920, video_frame=lambda: frame)
        def no_passthrough(*args):
            raise AssertionError('PS5 H264 deve recodificar em libx264')
        link.encoded_video_track = no_passthrough
        try:
            peer.addTransceiver('video', direction='recvonly')
            offer = SessionDescription.parse((await peer.createOffer()).sdp)
            for c in offer.media[0].rtp.codecs:
                if c.mimeType.lower() == 'video/h264':
                    c.parameters['level-asymmetry-allowed'] = '0'
            offer.media[0].rtp.codecs.append(main_codec(profile, asymmetry=asymmetry))
            offer.media[0].fmt.insert(0, 110)
            answer, _ = await hub.answer('offline', 'offline', dict(type='offer', sdp=str(offer), max_kbps=12000), link)
            codec = SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0]
            assert codec.mimeType.lower() == mime
            entry = hub.peers['offline']
            sent = await entry['video'].recv()
            assert (sent.width, sent.height) == (width, width * 9 // 16)
            assert entry['video'].frame_rate == 30
            if prefer:
                assert parse_h264_profile_level_id(codec.parameters['profile-level-id'])[1].value == (40 if width == 1920 else 31)
                sender = next(t.sender for t in entry['pc'].getTransceivers() if t.kind == 'video')
                result = await sender._next_encoded_frame(codec, entry['video'])
                assert result.payloads
                encoder = sender._RTCRtpSender__encoder.encoder
                assert encoder.codec.name == 'libx264'
                assert encoder.preset == 'ultrafast' and encoder.limit_bitrate
                assert encoder.max_bitrate == 6000000
                from aiortc.rtp import RtcpPsfbPacket, RTCP_PSFB_APP, pack_remb_fci
                await sender._handle_rtcp_packet(RtcpPsfbPacket(fmt=RTCP_PSFB_APP, ssrc=1, media_ssrc=sender._ssrc,
                    fci=pack_remb_fci(1500000, [sender._ssrc])))
                assert encoder.target_bitrate == 1500000
                await sender._handle_rtcp_packet(RtcpPsfbPacket(fmt=RTCP_PSFB_APP, ssrc=1, media_ssrc=sender._ssrc,
                    fci=pack_remb_fci(12000000, [sender._ssrc])))
                assert encoder.target_bitrate == 6000000
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline', ()):
                await entry['closing_task']
            await peer.close()
    asyncio.run(run())


@pytest.mark.parametrize('profile,size', [('4d4028', (1920, 1080)), ('42e028', (1920, 1080)), ('42001f', (1280, 720))])
def test_sps_and_decoder_match_negotiated_limits(profile, size):
    encoder = encoder_for(main_codec(profile), 6000, preset='ultrafast', hardware='nvenc', ps5_h264=True)
    frame = av.VideoFrame(*size, 'yuv420p')
    for plane in frame.planes:
        plane.update(bytes([128]) * plane.buffer_size)
    frame.pts, frame.time_base = 0, Fraction(1, 30)
    data = b''.join(b'\x00\x00\x01' + n for n in encoder._encode_frame(frame, True))
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    sps = next(n for kind, n in EncodedH264Buffer.nal_units(data) if kind == 7)
    assert parse_h264_profile_level_id(sps[4:7].hex())[1].value <= parse_h264_profile_level_id(profile)[1].value
    decoded = av.CodecContext.create('h264', 'r').decode(av.Packet(data))
    assert (decoded[0].width, decoded[0].height) == size


@pytest.mark.parametrize('kind', ['low_level', 'vp8_only', 'main31', 'limited_fs', 'limited_mbps'])
def test_incompatible_offer_fails_closed(monkeypatch, kind):
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = WebRtcHub(audio=False, prefer_h264=True)
        try:
            peer.addTransceiver('video', direction='recvonly')
            offer = SessionDescription.parse((await peer.createOffer()).sdp)
            if kind == 'low_level':
                offer.media[0].rtp.codecs = [main_codec('42001e')]
            elif kind == 'main31':
                offer.media[0].rtp.codecs = [main_codec('4d001f')]
            elif kind in ('limited_fs', 'limited_mbps'):
                codec = main_codec('420028')
                codec.parameters['max-fs' if kind == 'limited_fs' else 'max-mbps'] = 3600 if kind == 'limited_fs' else 108000
                offer.media[0].rtp.codecs = [codec]
            else:
                offer.media[0].rtp.codecs = [c for c in offer.media[0].rtp.codecs if c.mimeType.lower() == 'video/vp8']
            offer.media[0].fmt = [c.payloadType for c in offer.media[0].rtp.codecs]
            link = NS(running=True, video_fps=30, video_max_width=1920, video_frame=lambda: None)
            if kind in ('main31', 'limited_fs', 'limited_mbps'):
                answer, _ = await hub.answer('offline', 'offline', dict(type='offer', sdp=str(offer)), link)
                codec = SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0]
                assert codec.parameters['profile-level-id'].endswith('1f')
                assert hub.peers['offline']['video'].max_width == 1280
            else:
                with pytest.raises(Exception, match='A oferta nao permite H.264'):
                    await hub.answer('offline', 'offline', dict(type='offer', sdp=str(offer)), link)
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline', ()):
                await entry['closing_task']
            await peer.close()
    asyncio.run(run())


def test_small_ceiling_and_low_remb_are_respected():
    encoder = encoder_for(main_codec('420028'), 500, ps5_h264=True)
    assert encoder.target_bitrate == 500000
    encoder.target_bitrate = 100000
    assert encoder.target_bitrate == 100000
    encoder.target_bitrate = 12000000
    assert encoder.target_bitrate == 500000
