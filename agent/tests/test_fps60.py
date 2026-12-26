"""FPS60: relÃ³gio RTP e configuraÃ§Ã£o por conexÃ£o, sem console real."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

import av
import pytest

from consoleagent.webrtc import make_link_video_track
from consoleagent.runtime import target_from
from test_job_isolation import runtime, target
from test_psn_revisao import cfg


@pytest.mark.parametrize('fps', [30, 60])
def test_config_reaches_track_and_encoder(fps):
    from app.gamebridge.agent_client import AgentDelegatingAdapter
    from app.gamebridge.contract import ConsoleRef
    from aiortc.rtcrtpparameters import RTCRtpCodecParameters
    from consoleagent.video_encoder import encoder_for

    ref = ConsoleRef(console_id='c1', platform_code='PS4', method='remote_play', settings={'fps': fps})
    t = target_from(cfg(), 'c1', {'target': AgentDelegatingAdapter._target(ref)})
    assert t.fps == fps
    link = SimpleNamespace(running=True, video_fps=t.fps,
                           video_frame=lambda: av.VideoFrame(64, 64, 'yuv420p'))

    async def run():
        track = make_link_video_track(link)
        first = await track.recv()
        initial = first.pts
        second = await track.recv()
        assert second.pts - initial == 90000 // fps
        encoder = encoder_for(RTCRtpCodecParameters(mimeType='video/VP8', clockRate=90000), 6000)
        expected_timestamp = second.pts
        payload, timestamp = encoder.encode(second)
        # libvpx pode arredondar um tick na conversão de time_base para o relógio RTP.
        assert payload and abs(timestamp - expected_timestamp) <= 1
        assert encoder.codec.name == 'libvpx'
        track.stop()

    asyncio.run(run())


@pytest.mark.parametrize('value', [45, 'invalid', None])
def test_invalid_fps_falls_back_to_30(value):
    assert target_from(cfg(), 'c1', {'target': {'fps': value}}).fps == 30


def test_changed_fps_reconnects_idle_link_but_preserves_active_session(monkeypatch):
    rt, link = runtime(monkeypatch)
    assert rt.start_job(target(), 'connect').state == 'ok'
    assert link.video_fps == 30
    high = replace(target(), fps=60)
    assert rt.start_job(high, 'connect').state == 'ok'
    assert link.starts == 2 and link.stops == 1 and link.video_fps == 60
    assert rt.start_session('s1')[0]
    refused = rt.start_job(target(), 'connect')
    assert refused.step == 'ocupado'
    assert link.starts == 2 and link.stops == 1 and link.video_fps == 60
    rt.revoke('s1')
    assert rt.start_job(target(), 'connect').state == 'ok'
    assert link.video_fps == 30


@pytest.mark.parametrize('fps', [30, 60])
def test_remote_play_session_and_launch_spec_receive_fps(monkeypatch, fps):
    import json
    from consoleagent import links
    from pyremoteplay.const import FPS, Quality, Resolution, StreamType
    from pyremoteplay.stream_packets import get_launch_spec

    requested = []

    async def ready(*args):
        return True

    def create(*args, **options):
        requested.append(options)
        return SimpleNamespace(error='')

    dev = SimpleNamespace(is_on=True, host_type='PS4', create_session=create,
                          connect=ready, async_wait_for_session=ready,
                          controller=SimpleNamespace(start=lambda: None))
    link = links.DirectLink()
    monkeypatch.setattr(links, '_rp', lambda: (None, None, object))
    monkeypatch.setattr(links, 'load_profiles', lambda: object())
    monkeypatch.setattr(link, '_device', lambda _: dev)
    monkeypatch.setattr(link, '_user_for', lambda *args: 'test')
    monkeypatch.setattr(link, '_ensure_loop', lambda: None)
    monkeypatch.setattr(link, '_run', lambda coro, timeout: asyncio.run(coro))
    link.start(replace(target(), route='lan', host='192.0.2.1', fps=fps))
    assert requested[0]['fps'] == fps
    spec = get_launch_spec(b'x' * 16, 'PS4', Resolution.parse('720p'), FPS.parse(fps),
                           Quality.DEFAULT, StreamType.H264, False, 10, 1400)
    assert json.loads(spec.rstrip(b'\x00'))['streamResolutions'][0]['maxFps'] == fps


def test_measured_fps_has_no_30_fps_ceiling_or_configured_fallback(monkeypatch):
    from consoleagent import webrtc

    track = make_link_video_track(SimpleNamespace(running=False, video_fps=60))
    assert track.fps() is None
    monkeypatch.setattr(webrtc.time, 'monotonic', lambda: 10)
    track.sent.extend(7 + index / 60 for index in range(181))
    assert track.fps() == 60
    track.sent.clear()
    assert track.fps() is None
    track.stop()


def test_measured_fps_tolerates_equal_windows_clock_samples(monkeypatch):
    from consoleagent import webrtc

    track = make_link_video_track(SimpleNamespace(running=False, video_fps=60))
    monkeypatch.setattr(webrtc.time, 'monotonic', lambda: 10)
    track.sent.extend([10, 10])
    assert track.fps() is None  # sem intervalo observável, não inventar uma taxa
    track.stop()


def test_measured_fps_decays_when_frames_stop(monkeypatch):
    from consoleagent import webrtc

    track = make_link_video_track(SimpleNamespace(running=False, video_fps=60))
    track.sent.extend(7 + index / 60 for index in range(181))
    now = 10
    monkeypatch.setattr(webrtc.time, 'monotonic', lambda: now)
    assert track.fps() == 60
    for now, expected in [(11, 40), (12, 20), (13, 0), (14, 0)]:
        assert track.fps() == expected
    track.stop()


@pytest.mark.parametrize('fps,h264_only,kind,expected', [
    (30, False, 'direct', 30), (60, False, 'direct', 60),
    (60, True, 'direct', 30), (60, False, 'chiaki', 30),
])
def test_real_webrtc_encoding_rate_and_technical_limit(monkeypatch, fps, h264_only, kind, expected):
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription, RTCRtpSender
    from consoleagent.webrtc import WebRtcHub
    from consoleagent import webrtc

    monkeypatch.setattr(webrtc, 'make_audio_track', lambda: None)

    def frame():
        image = av.VideoFrame(64, 64, 'yuv420p')
        for plane in image.planes:
            plane.update(bytes([128]) * plane.buffer_size)
        return image

    async def run():
        hub = WebRtcHub(audio=True, prefer_h264=True)
        hub.set_video_60fps(True)  # card 449: 60 exige o parâmetro do painel
        hub.ice = []
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        try:
            transceiver = peer.addTransceiver('video', direction='recvonly')
            if h264_only:
                transceiver.setCodecPreferences([c for c in RTCRtpSender.getCapabilities('video').codecs
                                                  if c.mimeType.lower() == 'video/h264'])
            received = asyncio.Queue()
            peer.on('track', received.put_nowait)
            await peer.setLocalDescription(await peer.createOffer())
            link = SimpleNamespace(running=True, kind=kind, video_fps=30 if kind == 'chiaki' else fps,
                                   requested_fps=fps, video_frame=frame, audio_track=lambda: None)
            answer, message = await hub.answer('c1', 's1', {'type': 'offer', 'sdp': peer.localDescription.sdp}, link)
            assert message.startswith('Limitado a 30 FPS:') == (expected != fps)
            assert '(audio indisponivel no link; sessao sem audio)' in message
            await peer.setRemoteDescription(RTCSessionDescription(**answer))
            track = await asyncio.wait_for(received.get(), 3)
            frames = [await asyncio.wait_for(track.recv(), 3) for _ in range(12)]
            # RTP transporta o relógio real de saída até o decoder do cliente.
            intervals = [b.pts - a.pts for a, b in zip(frames, frames[1:])]
            assert sorted(intervals)[len(intervals) // 2] == 90000 // expected
            assert hub.peers['c1']['video'].frame_rate == expected
            sender = hub.peers['c1']['pc'].getSenders()[0]
            encoder = sender._RTCRtpSender__encoder
            assert encoder.codec.name == ('libvpx' if expected == 60 else 'libx264')
        finally:
            await peer.close()
            await hub.close('c1')

    asyncio.run(run())



def test_h264_hardware_keeps_60_without_downgrade(monkeypatch):
    """MEL-0135: com encoder H.264 por hardware o 60 FPS segue em H.264 (nível 3.2), sem rebaixar para 30."""
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription, RTCRtpSender
    from consoleagent.video_encoder import HardwareH264
    from consoleagent.webrtc import WebRtcHub
    from consoleagent import webrtc

    monkeypatch.setattr(webrtc, 'make_audio_track', lambda: None)

    def frame():
        image = av.VideoFrame(64, 64, 'yuv420p')
        for plane in image.planes:
            plane.update(bytes([128]) * plane.buffer_size)
        return image

    async def run():
        hub = WebRtcHub(audio=False, prefer_h264=True, video_h264_hardware='nvenc')
        hub.set_video_60fps(True)  # card 449: 60 exige o parâmetro do painel
        hub.ice = []
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        try:
            transceiver = peer.addTransceiver('video', direction='recvonly')
            transceiver.setCodecPreferences([c for c in RTCRtpSender.getCapabilities('video').codecs
                                              if c.mimeType.lower() == 'video/h264'])
            received = asyncio.Queue()
            peer.on('track', received.put_nowait)
            await peer.setLocalDescription(await peer.createOffer())
            link = SimpleNamespace(running=True, kind='direct', video_fps=60, requested_fps=60,
                                   video_frame=frame, audio_track=lambda: None)
            answer, message = await hub.answer('c1', 's1', {'type': 'offer', 'sdp': peer.localDescription.sdp}, link)
            assert not message.startswith('Limitado a 30 FPS')
            await peer.setRemoteDescription(RTCSessionDescription(**answer))
            track = await asyncio.wait_for(received.get(), 3)
            for _ in range(6):
                await asyncio.wait_for(track.recv(), 3)
            entry = hub.peers['c1']
            assert entry['video'].frame_rate == 60
            encoder = entry['pc'].getSenders()[0]._RTCRtpSender__encoder.encoder
            assert isinstance(encoder, HardwareH264) and encoder._frame_rate() == 60
        finally:
            await peer.close()
            await hub.close('c1')

    asyncio.run(run())
