import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_telemetry_aggregates_without_copying_ice_addresses():
    from consoleagent.media_telemetry import VideoTelemetry, ice_route

    metric = VideoTelemetry()
    for ms in range(1, 21):
        metric.record_encode(ms / 1000, 1280, 720)
    metric.record_output([b'a' * 125, b'b' * 125])
    metric.record_output([])
    row = metric.snapshot(2)
    assert row['fps_enviado'] == 0.5
    assert row['bitrate_efetivo_bps'] == 1000
    assert row['encode_p95_ms'] == 19
    assert row['quadros_sem_payload'] == 1
    assert row['resolucao'] == [1280, 720]
    assert metric.snapshot(2)['fps_enviado'] == 0
    pair = SimpleNamespace(
        local_candidate=SimpleNamespace(type='host', host='endereco privado'),
        remote_candidate=SimpleNamespace(type='relay', host='endereco privado'),
    )
    ice = SimpleNamespace(_connection=SimpleNamespace(_nominated={1: pair}))
    assert ice_route(ice) == 'turn'


def test_audio_monitor_does_not_consume_player_queue():
    from consoleagent.links import _make_receiver

    a, b = _make_receiver(object), _make_receiver(object)
    a.handle_audio('audio_a')
    b.handle_audio('audio_b')
    assert a.audio_snapshot() == ['audio_a']
    assert a.pop_audio() == 'audio_a'
    assert a.audio_snapshot() == ['audio_a']
    assert b.pop_audio() == 'audio_b'


def test_two_encoder_limits_with_concurrent_feedback():
    from concurrent.futures import ThreadPoolExecutor

    from aiortc.codecs import h264, vpx
    from aiortc.rtcrtpparameters import RTCRtpCodecParameters
    from consoleagent.video_encoder import encoder_for

    for module, codec_name in ((h264, 'H264'), (vpx, 'VP8')):
        codec = RTCRtpCodecParameters(mimeType=f'video/{codec_name}', clockRate=90000)
        original_limit = module.MAX_BITRATE
        a = encoder_for(codec, 1200)
        b = encoder_for(codec, 5000)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda encoder: setattr(encoder, 'target_bitrate', 4_000_000), (a, b)))
        assert a.target_bitrate == 1_200_000
        assert b.target_bitrate == 4_000_000
        assert module.MAX_BITRATE == original_limit


def test_libx264_preset_encodes_and_preserves_rtp_timestamp():
    from fractions import Fraction

    import av
    from aiortc.rtcrtpparameters import RTCRtpCodecParameters
    from consoleagent.video_encoder import encoder_for

    codec = RTCRtpCodecParameters(mimeType='video/H264', clockRate=90000)
    encoder = encoder_for(codec, 4000, preset='veryfast')
    frame = av.VideoFrame(64, 64, 'yuv420p')
    for plane in frame.planes:
        plane.update(bytes([128]) * plane.buffer_size)
    frame.pts, frame.time_base = 1, Fraction(1, 30)
    payloads, timestamp = encoder.encode(frame, True)
    assert payloads and timestamp == 3000
    assert encoder.preset == 'veryfast'
    assert encoder.codec.name == 'libx264'
    assert encoder.codec.profile == 'Baseline'


def test_hardware_failure_falls_back_for_this_encoder_only(monkeypatch, caplog):
    from fractions import Fraction

    import av
    from aiortc.rtcrtpparameters import RTCRtpCodecParameters
    from consoleagent.video_encoder import HardwareH264, encoder_for

    def fail(self, frame, bitrate):
        raise av.error.ExternalError(1, 'falha simulada')

    codec = RTCRtpCodecParameters(mimeType='video/H264', clockRate=90000)
    a = encoder_for(codec, 4000, preset='veryfast', hardware='nvenc')
    b = encoder_for(codec, 2500, hardware='qsv')
    monkeypatch.setattr(HardwareH264, '_open_hardware', fail)
    frame = av.VideoFrame(64, 64, 'yuv420p')
    for plane in frame.planes:
        plane.update(bytes([128]) * plane.buffer_size)
    frame.pts, frame.time_base = 1, Fraction(1, 30)
    payloads, _ = a.encode(frame)
    assert payloads and a.codec.name == 'libx264'
    assert a.hardware is None and b.hardware == 'qsv'
    assert a.target_bitrate == b.target_bitrate == 2_500_000
    assert 'fallback' in caplog.text and 'falha simulada' not in caplog.text


def test_idr_uses_takion_control_channel_and_no_payload_fields():
    from pyremoteplay.takion_pb2 import TakionMessage
    from remoteplay.media.idr import send_idr_request

    sent = []
    send_idr_request(SimpleNamespace(send_data=lambda *args: sent.append(args)))
    payload, flag, channel, protocol = sent[0]
    assert (flag, channel, protocol) == (1, 2, True)
    assert TakionMessage.FromString(payload).ListFields()[0][1] == TakionMessage.IDRREQUEST


def test_pli_fir_and_remb_are_forwarded_to_the_passthrough_track():
    import asyncio

    from aiortc.rtp import RTCP_PSFB_APP, RTCP_PSFB_FIR, RTCP_PSFB_PLI, RtcpPsfbPacket, pack_remb_fci
    from consoleagent.webrtc import connect_passthrough_feedback

    async def run():
        events = []
        sender = SimpleNamespace(_ssrc=12, _send_keyframe=lambda: events.append('aiortc'))

        async def original(packet):
            if packet.fmt in (RTCP_PSFB_PLI, RTCP_PSFB_FIR):
                sender._send_keyframe()

        sender._handle_rtcp_packet = original
        track = SimpleNamespace(fallback=False, request_keyframe=lambda: events.append('idr'),
                                apply_bandwidth=lambda bitrate: events.append(bitrate))
        connect_passthrough_feedback(sender, track)
        for fmt in (RTCP_PSFB_PLI, RTCP_PSFB_FIR):
            await sender._handle_rtcp_packet(RtcpPsfbPacket(fmt=fmt, ssrc=2, media_ssrc=12))
        for ssrc in (13, 12):
            await sender._handle_rtcp_packet(RtcpPsfbPacket(
                fmt=RTCP_PSFB_APP, ssrc=2, media_ssrc=0, fci=pack_remb_fci(500_000, [ssrc])))
        assert events == ['idr', 'aiortc', 'idr', 'aiortc', 500_000]

    asyncio.run(run())


@pytest.mark.parametrize('fps', [30, 60])
def test_two_loopback_offers_keep_video_control_and_feedback_independent(fps):
    import asyncio
    import json

    import av
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc.rtp import RTCP_PSFB_APP, RtcpPsfbPacket, pack_remb_fci
    import numpy as np
    from consoleagent.links import _make_receiver, make_receiver_audio_track
    from consoleagent.webrtc import WebRtcHub

    async def run():
        hub = WebRtcHub(audio=True, prefer_h264=True)
        hub.set_video_60fps(True)  # card 449: 60 exige o parâmetro do painel
        hub.ice = []
        clients = [RTCPeerConnection(RTCConfiguration(iceServers=[])) for _ in range(2)]
        applied = [[], []]
        captures = []

        async def connect(index, pc):
            console_id = f'console-{index}'
            value = (54, 190)[index]
            max_kbps = (1200, 5000)[index]
            pc.addTransceiver('video', direction='recvonly')
            pc.addTransceiver('audio', direction='recvonly')
            data = pc.createDataChannel('locaplay-controls', ordered=False, maxRetransmits=0)
            audio_frames, video_frames = asyncio.Queue(), asyncio.Queue()
            ready = asyncio.Event()
            data.on('open', ready.set)
            pc.on('track', lambda track: (audio_frames if track.kind == 'audio' else video_frames).put_nowait(track))

            def video_frame():
                frame = av.VideoFrame(64, 64, 'yuv420p')
                for plane, color in zip(frame.planes, (value, 128, 128)):
                    plane.update(bytes([color]) * plane.buffer_size)
                return frame

            await pc.setLocalDescription(await pc.createOffer())
            offer = {'sdp': pc.localDescription.sdp, 'type': 'offer', 'max_kbps': max_kbps}
            receiver = _make_receiver(object)
            frequency = (400, 800)[index]
            signal = (12_000 * np.sin(np.arange(960) * 2 * np.pi * frequency / 48_000)).astype(np.int16)
            async def capture_audio():
                # Fonte contínua: o player agora descarta backlog acima de 40 ms.
                while True:
                    samples = np.repeat(signal, 2).reshape(1, -1)
                    audio = av.AudioFrame.from_ndarray(samples, format='s16', layout='stereo')
                    audio.sample_rate = 48_000
                    receiver.handle_audio(audio)
                    await asyncio.sleep(.020)

            captures.append(asyncio.create_task(capture_audio()))
            link = SimpleNamespace(running=True, video_frame=video_frame, receiver=receiver, video_fps=fps)
            link.audio_track = lambda: make_receiver_audio_track(link)
            answer, _ = await hub.answer(console_id, f'session-{index}', offer, link, applied[index].append)
            await pc.setRemoteDescription(RTCSessionDescription(**answer))
            track = await asyncio.wait_for(video_frames.get(), 5)
            audio_track = await asyncio.wait_for(audio_frames.get(), 5)
            for _ in range(4):
                audio = await asyncio.wait_for(audio_track.recv(), 5)
            channel = audio.to_ndarray().reshape(-1, 2)[:, 0]
            observed_frequency = np.argmax(abs(np.fft.rfft(channel))) * 48_000 / len(channel)
            assert observed_frequency == frequency
            frame = await asyncio.wait_for(track.recv(), 5)
            assert abs(frame.to_ndarray(format='yuv420p')[:64].mean() - value) < 5
            await asyncio.wait_for(ready.wait(), 5)
            data.send(json.dumps({'type': 'button', 'name': ('cross', 'circle')[index], 'pressed': True, 'seq': 1}))
            entry = hub.peers[console_id]
            sender = next(s for s in entry['pc'].getSenders() if s.track and s.track.kind == 'video')
            encoder = sender._RTCRtpSender__encoder
            assert encoder.codec.name == ('libx264' if fps == 30 else 'libvpx')
            await sender._handle_rtcp_packet(RtcpPsfbPacket(
                fmt=RTCP_PSFB_APP, ssrc=1, media_ssrc=0, fci=pack_remb_fci(4_000_000, [sender._ssrc])))
            assert encoder.target_bitrate == (1_200_000, 4_000_000)[index]
            await asyncio.wait_for(entry['control'].queue.join(), 5)
            return track

        try:
            tracks = await asyncio.gather(*(connect(index, pc) for index, pc in enumerate(clients)))
            for _ in range(100):
                if all(applied):
                    break
                await asyncio.sleep(.01)
            assert [commands[0]['name'] for commands in applied] == ['cross', 'circle']
            await hub.close('console-0')
            next_frame = await asyncio.wait_for(tracks[1].recv(), 5)
            assert next_frame is not None and 'console-1' in hub.peers
        finally:
            for task in captures:
                task.cancel()
            await asyncio.gather(*captures, return_exceptions=True)
            await asyncio.gather(*(pc.close() for pc in clients))
            await asyncio.gather(*(hub.close(f'console-{n}') for n in range(2)))

    asyncio.run(run())
