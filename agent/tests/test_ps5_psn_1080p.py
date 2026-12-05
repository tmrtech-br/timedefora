"""MEL-0079: somente mídia sintética, sem agente ou console."""
import base64
import json
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

import av
import pytest

from consoleagent.config import AgentConfig, ConfigError, load
from consoleagent.links import PsnLink
from consoleagent.webrtc import make_link_video_track
from remoteplay.psn.media import MediaNegotiationError, open_ps4_media, stream_options
from remoteplay.psn.native import open_authorized_connection
from remoteplay.psn.play_session import RemotePlaySessionError


@pytest.mark.parametrize('value', ['true', 'false', 0, 1, None, [], {}])
def test_invalid_flag(tmp_path, value):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(dict(api_url='offline', agent_token='synthetic',
                                   api_to_agent_token='synthetic', ps5_psn_1080p_enabled=value)))
    with pytest.raises(ConfigError, match='ps5_psn_1080p_enabled'):
        load(path)


def test_default_and_profiles():
    assert AgentConfig('offline', 'synthetic', 'synthetic').ps5_psn_1080p_enabled is False
    assert stream_options('1080p', 60, 20000, platform='PS5') == dict(
        resolution='720p', fps=30, quality='medium')
    assert stream_options('360p', 60, 2000, platform='PS5', ps5_1080p=True) == dict(
        resolution='1080p', fps=30, quality='very_high')
    assert stream_options('1080p', 60, 6000, ps5_1080p=True) == stream_options('1080p', 60, 6000)


class Store:
    def get(self, key):
        return dict(status='linked', account_id=base64.b64encode((42).to_bytes(8, 'little')).decode())

    async def access_token(self, key, renew):
        return 'synthetic'


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled,refuse,size,expected', [
    (False, False, (1280, 720), ['720p']),
    (True, False, (1920, 1080), ['1080p']),
    (True, False, (1280, 720), ['1080p']),
    (True, True, (1280, 720), ['1080p', '720p']),
])
async def test_request_actual_and_refusal(monkeypatch, caplog, enabled, refuse, size, expected):
    calls, closed = [], []
    receiver = NS(latest_video=None)
    target = NS(platform='PS5', ps5_psn_authorized=True, psn_account_id='synthetic',
                psn_device_uid='ab' * 32)

    @asynccontextmanager
    async def connection(*args, **kw):
        calls.append(kw)
        try:
            if refuse and kw['resolution'] == '1080p':
                raise MediaNegotiationError('recusa sintética')
            receiver.latest_video = av.VideoFrame(*size, 'yuv420p')
            yield NS()
        finally:
            closed.append(kw['resolution'])

    monkeypatch.setattr('remoteplay.psn.connection.open_psn_connection', connection)
    caplog.set_level(logging.INFO, logger='consoleagent.psn_video')
    async with open_authorized_connection(None, Store(), target, receiver, None, enabled=True,
                                          ps5_1080p=enabled):
        assert receiver.latest_video.width == size[0]
    assert [c['resolution'] for c in calls] == expected
    assert closed == expected
    assert all(c['fps'] == 30 for c in calls)
    assert [c['quality'] for c in calls] == [('very_high' if r == '1080p' else 'medium') for r in expected]
    assert f'recebida={size[0]}x{size[1]}' in caplog.text
    assert f'pedida={expected[0]}' in caplog.text


@pytest.mark.asyncio
async def test_consumer_error_does_not_retry(monkeypatch):
    calls = []

    @asynccontextmanager
    async def connection(*a, **kw):
        calls.append(kw)
        yield NS()

    monkeypatch.setattr('remoteplay.psn.connection.open_psn_connection', connection)
    target = NS(platform='PS5', ps5_psn_authorized=True, psn_account_id='synthetic', psn_device_uid='ab' * 32)
    with pytest.raises(RemotePlaySessionError):
        async with open_authorized_connection(None, Store(), target, NS(latest_video=None), None,
                                              enabled=True, ps5_1080p=True):
            raise RemotePlaySessionError('erro posterior à abertura')
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled,platform,width', [(False, 'PS5', 1280), (True, 'PS5', 1920), (True, 'PS4', 1280)])
async def test_browser_width_is_scoped(enabled, platform, width):
    link = PsnLink(ps5_psn_1080p_enabled=enabled)
    link._video_platform = platform
    link.video_frame = lambda: av.VideoFrame(1920, 1080, 'yuv420p')
    # Evita estado real de sessão; o teste exercita a trilha real.
    class RunningLink:
        running = True
        video_fps = 30
        video_max_width = link.video_max_width
        video_frame = staticmethod(link.video_frame)
    track = make_link_video_track(RunningLink(), 1280)
    try:
        frame = await track.recv()
        assert (frame.width, frame.height) == (width, width * 9 // 16)
    finally:
        track.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('resolution,quality', [('1080p', 'very_high'), ('720p', 'medium')])
async def test_profile_reaches_library(monkeypatch, resolution, quality):
    import asyncio
    from unittest.mock import Mock
    seen = []

    class Session:
        is_stopped = False
        def __init__(self, *a, **kw):
            seen.append(kw)
            self._thread_executor = Mock()
        async def start_negotiated_stream(self, *a, **kw):
            assert kw == dict(host_type='PS5')
        def stop(self):
            self.is_stopped = True

    class Udp:
        transport = Mock()
        transport.is_closing.return_value = False
        async def receive_peer_packet(self):
            await asyncio.Future()

    monkeypatch.setattr('remoteplay.psn.media.Session', Session)
    monkeypatch.setattr('remoteplay.psn.media.control_probe_responder', lambda *a: None)
    receiver = NS(latest_video=av.VideoFrame(1280, 720), audio_snapshot=lambda: [object()])
    async with open_ps4_media(Udp(), dict(addr='192.0.2.1', port=9296), {}, {}, None, b'id',
                              receiver, platform='PS5', resolution=resolution, fps=60, quality='low'):
        assert seen[0]['resolution'] == resolution
        assert seen[0]['quality'] == quality
        assert seen[0]['fps'] == 30


@pytest.mark.asyncio
async def test_high_resolution_prefers_vp8_and_encodes():
    from fractions import Fraction
    from aiortc import RTCConfiguration, RTCPeerConnection
    from aiortc.codecs.vpx import Vp8Decoder
    from aiortc.jitterbuffer import JitterFrame
    from consoleagent.webrtc import WebRtcHub
    from consoleagent.video_encoder import encoder_for
    from aiortc.rtcrtpparameters import RTCRtpCodecParameters
    link = NS(running=True, video_fps=30, video_max_width=1920,
              video_frame=lambda: av.VideoFrame(1920, 1080, 'yuv420p'))
    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    peer.addTransceiver('video', direction='recvonly')
    hub = WebRtcHub(ice_servers=[], audio=False, prefer_h264=False)
    try:
        offer = await peer.createOffer()
        answer = await hub.answer('synthetic', 'synthetic', dict(type=offer.type, sdp=offer.sdp), link)
        video = next(t for t in hub.peers['synthetic']['pc'].getTransceivers() if t.kind == 'video')
        assert video._codecs[0].mimeType == 'video/VP8'
        assert 'VP8' in answer[0]['sdp']
    finally:
        await hub.close('synthetic')
        for entry in hub._closing.get('synthetic', ()):
            await entry['closing_task']
        await peer.close()
    encoder = encoder_for(RTCRtpCodecParameters(mimeType='video/VP8', clockRate=90000), 6000)
    frame = av.VideoFrame(1920, 1080, 'yuv420p')
    for plane in frame.planes:
        plane.update(bytes([128]) * plane.buffer_size)
    frame.pts, frame.time_base = 0, Fraction(1, 30)
    payloads, timestamp = encoder.encode(frame, True)
    from aiortc.codecs.vpx import VpxPayloadDescriptor
    data = b''.join(VpxPayloadDescriptor.parse(p)[1] for p in payloads)
    frames = Vp8Decoder().decode(JitterFrame(data, timestamp))
    assert (frames[0].width, frames[0].height) == (1920, 1080)


@pytest.mark.asyncio
@pytest.mark.parametrize('error,enabled,attempts', [
    (MediaNegotiationError, True, 2), (MediaNegotiationError, False, 1),
    (RemotePlaySessionError, True, 1), (ValueError, True, 1),
])
async def test_failure_is_bounded_and_does_not_retry_auth(monkeypatch, error, enabled, attempts):
    calls = []
    @asynccontextmanager
    async def connection(*a, **kw):
        calls.append(kw)
        raise error('recusa sintética')
        yield
    monkeypatch.setattr('remoteplay.psn.connection.open_psn_connection', connection)
    target = NS(platform='PS5', ps5_psn_authorized=True, psn_account_id='synthetic', psn_device_uid='ab' * 32)
    with pytest.raises(error):
        async with open_authorized_connection(None, Store(), target, NS(latest_video=None), None,
                                              enabled=True, ps5_1080p=enabled):
            pytest.fail('sessão recusada')
    assert len(calls) == attempts


@pytest.mark.parametrize('value', [False, True])
def test_valid_flag(tmp_path, value):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(dict(api_url='offline', agent_token='synthetic',
                                   api_to_agent_token='synthetic', ps5_psn_1080p_enabled=value)))
    assert load(path).ps5_psn_1080p_enabled is value
