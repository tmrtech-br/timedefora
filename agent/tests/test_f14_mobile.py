"""F1.4: ofertas sintéticas, negociação e SPS reais, sem rede ou console."""
import asyncio
import copy
from fractions import Fraction
from types import SimpleNamespace as NS

import av
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection, RTCRtpSender
from aiortc.sdp import SessionDescription, parse_h264_profile_level_id

from consoleagent import video_encoder as ve
from consoleagent.video_quality import QualityExperiment
from test_h264_main import main_codec, no_network


async def offer_for(peer, profiles, *, extra=None, packet_mode='1'):
    peer.addTransceiver('video', direction='recvonly')
    offer = SessionDescription.parse((await peer.createOffer()).sdp)
    codecs = [main_codec(p, mode=packet_mode, asymmetry='1') for p in profiles]
    for index, codec in enumerate(codecs):
        codec.payloadType = 110 + index
        codec.parameters.update(extra or {})
    offer.media[0].rtp.codecs = codecs
    offer.media[0].fmt = [c.payloadType for c in codecs]
    return str(offer)


@pytest.mark.parametrize('family,profiles,width,fps,expected', [
    ('ios', ('640c1f', '42e01f'), 1920, 30, ('42e01f', 1280, 30)),
    ('android', ('640028', '42e01f'), 1920, 30, ('640028', 1920, 30)),
    ('android', ('42e020',), 1280, 60, ('42e020', 1280, 60)),
    ('android', ('42e01f',), 1280, 60, ('42e01f', 1280, 30)),
    ('ios', ('42e028',), 1920, 30, ('42e028', 1920, 30)),
    ('desktop', ('4d001f', '640028', '42e01f'), 1920, 30, ('4d0028', 1920, 30)),
])
def test_hub_capacity_negotiation_and_real_sps(monkeypatch, caplog, family, profiles, width, fps, expected):
    from consoleagent.webrtc import WebRtcHub
    from consoleagent import perf_diagnostics
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: None)
    before = copy.deepcopy(RTCRtpSender.getCapabilities('video'))
    quality = QualityExperiment.from_local({'enabled': True, 'mobile_capacity_fallback': True})
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = WebRtcHub(audio=False, prefer_h264=True, video_h264_preset='ultrafast')
        hub.set_video_60fps(True)  # card 449: 60 exige o parâmetro do painel
        frame = av.VideoFrame(width, width * 9 // 16, 'yuv420p')
        for plane in frame.planes:
            plane.update(bytes([128]) * plane.buffer_size)
        link = NS(running=True, video_fps=fps, video_max_width=width,
                  video_frame=lambda: frame, video_quality_experiment=quality)
        try:
            sdp = await offer_for(peer, profiles)
            with caplog.at_level('INFO'):
                answer, _ = await hub.answer('offline', 'offline', dict(type='offer', sdp=sdp,
                    device_family=family, max_kbps=6000, user_agent='secret-user-agent'), link)
            entry = hub.peers['offline']
            codec = SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0]
            track = entry['video']
            assert codec.parameters['profile-level-id'] == expected[0]
            assert (track.max_width, track.frame_rate) == expected[1:]
            assert link.video_quality_experiment is quality
            if family == 'desktop':
                assert 'event=h264.mobile_capacity' not in caplog.text
                return  # O experimento NVENC desktop não é executado no host de testes.
            sender = next(t.sender for t in entry['pc'].getTransceivers() if t.kind == 'video')
            encoded = await sender._next_encoded_frame(codec, track)
            encoder = sender._RTCRtpSender__encoder.encoder
            assert type(encoder) is ve.CapacityH264
            assert encoder.max_bitrate <= 6_000_000
            assert encoder._frame_rate() == expected[2]
            decoder = av.CodecContext.create('h264', 'r')
            from aiortc.codecs.h264 import H264PayloadDescriptor
            data = b''.join(H264PayloadDescriptor.parse(p)[1] for p in encoded.payloads)
            frames = decoder.decode(av.Packet(data))
            assert frames and frames[0].width == expected[1]
            sps = next(n for kind, n in EncodedH264Buffer.nal_units(data) if kind == 7)
            start = 4 if sps.startswith(b'\x00\x00\x00\x01') else 3
            assert parse_h264_profile_level_id(sps[start + 1:start + 4].hex()) == parse_h264_profile_level_id(expected[0])
            assert 'event=h264.mobile_capacity' in caplog.text
            if '640c1f' in profiles:
                assert 'constrained_high_sps_indisponivel' in caplog.text
            assert 'secret-user-agent' not in caplog.text
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline', ()):
                await entry['closing_task']
            await peer.close()
    asyncio.run(run())
    assert before == RTCRtpSender.getCapabilities('video')


@pytest.mark.parametrize('extra,expected', [
    ({}, (1920, 30)),
    ({'max-fs': '3600'}, (1280, 30)),
    ({'max-mbps': '108000'}, (1280, 30)),
    ({'max-fs': 'invalid'}, None),
    ({'max-mbps': '-1'}, None),
    ({'max-br': '0'}, None),
])
def test_fmtp_limits_are_never_exceeded(extra, expected):
    from consoleagent.h264_negotiation import select_mobile_capability
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        try:
            sdp = await offer_for(peer, ('64002a', '42e028'), extra=extra)
            selection = select_mobile_capability(sdp, width=1920, fps=30)
            assert (None if selection is None else (selection.width, selection.fps)) == expected
        finally:
            await peer.close()
    asyncio.run(run())


def test_flag_is_strict_and_defaults_off():
    assert not QualityExperiment().mobile_capacity_fallback
    for bad in ('true', 1, None):
        with pytest.raises(ValueError):
            QualityExperiment.from_local({'mobile_capacity_fallback': bad})


@pytest.mark.parametrize('profiles,width,fps,expected', [
    (('640028', '4d0028', '42e028'), 1920, 30, ('High', 40, 1920, 30)),
    (('4d0020', '42e01f'), 1920, 60, ('Main', 32, 1280, 60)),
    (('42e01f',), 1920, 60, ('Baseline', 31, 1280, 30)),
    (('64002a',), 1920, 60, ('High', 40, 1920, 30)),  # Nunca 1080p60.
    (('640c28', '42e028'), 1920, 30, ('Baseline', 40, 1920, 30)),
    (('zzzzzz', '42e01f'), 1920, 30, ('Baseline', 31, 1280, 30)),
    (('42e01e',), 1920, 30, None),  # Asym=1 não eleva nível.
    (('640c28',), 1920, 30, None),
])
def test_selection_order_levels_and_invalid_profiles(profiles, width, fps, expected):
    from consoleagent.h264_negotiation import select_mobile_capability
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        try:
            choice = select_mobile_capability(await offer_for(peer, profiles), width=width, fps=fps)
            assert (None if choice is None else (choice.profile, choice.level, choice.width, choice.fps)) == expected
        finally:
            await peer.close()
    asyncio.run(run())


def test_connection_isolation_bitrate_ceiling_and_version_guard(monkeypatch):
    from consoleagent.h264_negotiation import enable_mobile_for_connection
    from aiortc import RTCSessionDescription
    import aiortc
    async def run():
        peer, first, second = [RTCPeerConnection(RTCConfiguration(iceServers=[])) for _ in range(3)]
        try:
            sdp = await offer_for(peer, ('640028', '42e01f'), extra={'max-br': '300'})
            first.addTransceiver('video', direction='sendonly')
            second.addTransceiver('video', direction='sendonly')
            before = copy.deepcopy(RTCRtpSender.getCapabilities('video'))
            choice = enable_mobile_for_connection(first, sdp, width=1920, fps=30)
            assert choice.max_kbps == 300
            encoder = ve.encoder_for(choice.codec, 6000, mobile_capacity=choice)
            encoder.target_bitrate = 10_000_000
            assert encoder.target_bitrate == encoder.max_bitrate == 300_000
            for pc in (first, second):
                await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type='offer'))
            assert first.getTransceivers()[0]._codecs[0].parameters['profile-level-id'] == '640028'
            assert second.getTransceivers()[0]._codecs[0].parameters['profile-level-id'] == '42e01f'
            assert RTCRtpSender.getCapabilities('video') == before
            original = second.setRemoteDescription
            monkeypatch.setattr(aiortc, '__version__', 'unsupported')
            assert enable_mobile_for_connection(second, sdp, width=1920, fps=30) is None
            assert second.setRemoteDescription == original
        finally:
            for pc in (peer, first, second):
                await pc.close()
    asyncio.run(run())


def test_mode0_retains_legacy_safe_fallback(monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO, logger='consoleagent.webrtc')
    from consoleagent.webrtc import WebRtcHub
    from consoleagent import perf_diagnostics
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: None)
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = WebRtcHub(audio=False)
        link = NS(running=True, video_fps=30, video_max_width=1920,
                  video_frame=lambda: av.VideoFrame(1920, 1080, 'yuv420p'),
                  video_quality_experiment=QualityExperiment(enabled=True, mobile_capacity_fallback=True))
        try:
            sdp = await offer_for(peer, ('42e01f',), packet_mode='0')
            answer, _ = await hub.answer('offline', 'offline', {'type': 'offer', 'sdp': sdp}, link)
            codec = SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0]
            track = hub.peers['offline']['video']
            assert (track.max_width, track.frame_rate) == (1280, 30)
            assert codec.parameters['packetization-mode'] == '0'
            sender = next(t.sender for t in hub.peers['offline']['pc'].getTransceivers() if t.kind == 'video')
            encoded = await sender._next_encoded_frame(codec, track)
            assert encoded.payloads and all(1 <= (p[0] & 31) <= 23 for p in encoded.payloads)
            assert type(sender._RTCRtpSender__encoder.encoder) is ve.SingleNalH264
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline', ()):
                await entry['closing_task']
            await peer.close()
    asyncio.run(run())
    records = [r.getMessage() for r in caplog.records if 'event=webrtc.etapa' in r.getMessage()]
    assert any('etapa=oferta' in r and 'tempo_ms=' in r for r in records)
    assert any('etapa=resposta' in r and 'tempo_ms=' in r for r in records)
    assert any('etapa=coleta_ice' in r and 'tempo_ms=' in r for r in records)
    assert all('offline' not in r and 'candidate:' not in r for r in records)


def test_capacity_without_encoder_hook_uses_safe_fallback(monkeypatch):
    from consoleagent import webrtc
    monkeypatch.setattr(webrtc, 'observe_sender', lambda *a: False)
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = webrtc.WebRtcHub(audio=False)
        link = NS(running=True, video_fps=30, video_max_width=1920,
                  video_frame=lambda: av.VideoFrame(1920, 1080, 'yuv420p'),
                  video_quality_experiment=QualityExperiment(enabled=True, mobile_capacity_fallback=True))
        try:
            sdp = await offer_for(peer, ('42e028',))
            answer, _ = await hub.answer('offline', 'offline', {'type': 'offer', 'sdp': sdp}, link)
            track = hub.peers['offline']['video']
            codec = SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0]
            assert (track.max_width, track.frame_rate) == (1280, 30)
            assert codec.parameters['profile-level-id'] == '42e01f'
            sender = next(t.sender for t in hub.peers['offline']['pc'].getTransceivers() if t.kind == 'video')
            assert (await sender._next_encoded_frame(codec, track)).payloads
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline', ()):
                await entry['closing_task']
            await peer.close()
    asyncio.run(run())


@pytest.mark.parametrize('damage', ['enable_error', 'select_error', 'partial_enable_error',
                                   'encoder_mismatch', 'vp8_only', 'duplicate_video'])
def test_capacity_errors_keep_session_open(monkeypatch, caplog, damage):
    from consoleagent import webrtc, h264_negotiation as negotiation
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    def broken(*args, **kwargs):
        raise RuntimeError('secret-diagnostic-value')
    if damage == 'enable_error':
        monkeypatch.setattr(negotiation, 'enable_mobile_for_connection', broken)
    elif damage == 'select_error':
        monkeypatch.setattr(negotiation, 'select_mobile_capability', broken)
    elif damage == 'partial_enable_error':
        original = negotiation.enable_mobile_for_connection
        def partial(*args, **kwargs):
            original(*args, **kwargs)
            broken()
        monkeypatch.setattr(negotiation, 'enable_mobile_for_connection', partial)
    elif damage == 'encoder_mismatch':
        original = ve.encoder_for
        def mismatched(codec, *args, **kwargs):
            if kwargs.get('mobile_capacity') is not None:
                codec = copy.deepcopy(codec)
                codec.parameters['level-asymmetry-allowed'] = '0'
            return original(codec, *args, **kwargs)
        monkeypatch.setattr(ve, 'encoder_for', mismatched)
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = webrtc.WebRtcHub(audio=False)
        frame = av.VideoFrame(1920, 1080, 'yuv420p')
        for plane in frame.planes:
            plane.update(bytes([128]) * plane.buffer_size)
        link = NS(running=True, video_fps=30, video_max_width=1920, video_frame=lambda: frame,
                  video_quality_experiment=QualityExperiment(enabled=True, mobile_capacity_fallback=True))
        try:
            sdp = await offer_for(peer, ('42e028',))
            if damage == 'vp8_only':
                offer = SessionDescription.parse(sdp)
                from aiortc.rtcrtpparameters import RTCRtpCodecParameters
                offer.media[0].rtp.codecs = [RTCRtpCodecParameters(
                    mimeType='video/VP8', clockRate=90000, payloadType=96)]
                offer.media[0].fmt = [96]
                sdp = str(offer)
            elif damage == 'duplicate_video':
                offer = SessionDescription.parse(sdp)
                duplicate = copy.deepcopy(offer.media[0])
                duplicate.rtp.muxId = 'second-video'
                offer.media.append(duplicate)
                sdp = str(offer)
            with caplog.at_level('INFO'):
                answer, _ = await hub.answer('offline', 'offline', {'type': 'offer', 'sdp': sdp}, link)
                codec = SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0]
                track = hub.peers['offline']['video']
                sender = next(t.sender for t in hub.peers['offline']['pc'].getTransceivers() if t.sender.track is track)
                encoded = await sender._next_encoded_frame(codec, track)
            assert encoded.payloads
            assert (track.max_width, track.frame_rate) == (1280, 30)
            assert not isinstance(sender._RTCRtpSender__encoder.encoder, ve.CapacityH264)
            assert 'secret-diagnostic-value' not in caplog.text
            if damage == 'vp8_only':
                assert codec.mimeType.lower() == 'video/vp8'
            if damage.endswith('error'):
                assert 'acao=padrao_720p30' in caplog.text
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline', ()):
                await entry['closing_task']
            await peer.close()
    asyncio.run(run())


def test_mobile_negotiation_without_local_h264_is_transactional(monkeypatch):
    from aiortc.codecs import CODECS
    from consoleagent.h264_negotiation import enable_mobile_for_connection
    async def run():
        peer, local = [RTCPeerConnection(RTCConfiguration(iceServers=[])) for _ in range(2)]
        try:
            sdp = await offer_for(peer, ('42e028',))
            transceiver = local.addTransceiver('video', direction='sendonly')
            method, preferences = local.setRemoteDescription, transceiver._preferred_codecs
            monkeypatch.setitem(CODECS, 'video', [c for c in CODECS['video'] if c.mimeType.lower() != 'video/h264'])
            assert enable_mobile_for_connection(local, sdp, width=1920, fps=30) is None
            assert local.setRemoteDescription == method
            assert transceiver._preferred_codecs == preferences
        finally:
            await peer.close()
            await local.close()
    asyncio.run(run())
