"""#292: five offline sender lifetimes, in a fresh process without automatic GC."""
import asyncio
import gc
import json
import subprocess
import sys
import weakref
from collections import Counter
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest


async def measure(mode):
    import av
    from aiortc import RTCRtpSender, VideoStreamTrack
    from aiortc.rtcrtpparameters import RTCRtpCodecParameters, RTCRtpSendParameters
    from consoleagent.media_telemetry import VideoTelemetry, observe_sender

    class Transport:
        state = 'connected'

        def __init__(self):
            self.sent = asyncio.Event()

        def _register_rtp_sender(self, sender, parameters):
            pass

        def _unregister_rtp_sender(self, sender):
            pass

        async def _send_rtp(self, data):
            self.sent.set()

    class Track(VideoStreamTrack):
        fallback = False

        def first_packet_sent(self):
            self.packet_sent = True

        async def recv(self):
            if hasattr(self, 'frame_sent'):
                await asyncio.Event().wait()
            self.frame_sent = True
            frame = av.VideoFrame(16, 16, 'yuv420p')
            for plane in frame.planes:
                plane.update(bytes(plane.buffer_size))
            frame.pts, frame.time_base = 0, Fraction(1, 90000)
            return frame

    refs, encoders, context_ids, metrics_objects = [], [], [], []
    codec = RTCRtpCodecParameters(mimeType='video/H264', clockRate=90000, payloadType=96)
    gc.disable()
    for _ in range(5):
        transport, track = Transport(), Track()
        sender = RTCRtpSender(track, transport)
        if mode != 'control':
            metrics = VideoTelemetry()
            if mode == 'diagnostics':
                from consoleagent.media_telemetry import VideoDiagnostics
                metrics.diagnostics = VideoDiagnostics()
            assert observe_sender(sender, metrics)
            metrics_objects.append(metrics)
            del metrics
        if mode == 'fps':
            from consoleagent.webrtc import attach_fps_adapter
            attach_fps_adapter(sender, track, SimpleNamespace(fps=30))
        if mode == 'passthrough':
            from consoleagent.webrtc import connect_passthrough_feedback
            connect_passthrough_feedback(sender, track)
        await sender.send(RTCRtpSendParameters(codecs=[codec]))
        await asyncio.wait_for(transport.sent.wait(), 5)
        if mode == 'passthrough':
            assert track.packet_sent
        encoder = sender._RTCRtpSender__encoder
        if mode != 'control':
            encoder = encoder.encoder
        assert encoder.codec is not None
        encoders.append(weakref.ref(encoder))
        context_ids.append(id(encoder.codec))
        refs.append(weakref.ref(sender))
        del encoder
        await sender.stop()
        assert sender._RTCRtpSender__encoder is None
        # Join offline encoding workers before measuring: a worker may still
        # own its completed WorkItem briefly after delivering the result.
        del sender, track, transport
        # Drain completed task callbacks without invoking the cyclic collector.
        for _ in range(3):
            await asyncio.sleep(0)

    await asyncio.get_running_loop().shutdown_default_executor()

    def snapshot():
        referrers = Counter()
        for ref in refs:
            if ref() is not None:
                referrers.update(type(item).__name__ for item in gc.get_referrers(ref()))
        return {'senders': sum(ref() is not None for ref in refs),
                'encoders': sum(ref() is not None for ref in encoders),
                # PyAV contexts do not support weakref; inspect their tracked IDs.
                'contexts': sum(type(item) is av.VideoCodecContext and id(item) in context_ids
                                for item in gc.get_objects()),
                'referrers': dict(referrers)}

    before = snapshot()
    if before['senders'] == 0:
        assert all(metrics.rtt_source() is None for metrics in metrics_objects)
    metrics_objects.clear()
    gc.collect()
    after = snapshot()
    gc.enable()
    return {'mode': mode, 'without_gc': before, 'with_gc': after,
            'aiortc': __import__('aiortc').__version__, 'av': av.__version__}


@pytest.mark.parametrize('mode', ['control', 'telemetry', 'fps', 'passthrough', 'diagnostics'])
def test_closed_senders_release_without_collect(mode):
    pytest.importorskip('aiortc')
    result = subprocess.run([sys.executable, str(Path(__file__).resolve()), mode],
                            capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stderr
    row = json.loads(result.stdout)
    print(json.dumps(row))
    assert row['without_gc']['encoders'] == row['without_gc']['contexts'] == 0
    assert row['without_gc']['senders'] == 0
    assert row['with_gc']['senders'] == 0


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    print(json.dumps(asyncio.run(measure(sys.argv[1]))))
