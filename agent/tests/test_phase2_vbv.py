from fractions import Fraction

import av
from aiortc.rtcrtpparameters import RTCRtpCodecParameters

from consoleagent.video_encoder import encoder_for


def test_vbv_uses_session_target_when_reopening():
    codec = RTCRtpCodecParameters(mimeType='video/H264', clockRate=90000)
    encoder = encoder_for(codec, 4000, limit_bitrate=True)
    frame = av.VideoFrame(64, 64, 'yuv420p')
    for plane in frame.planes:
        plane.update(bytes([128]) * plane.buffer_size)
    for index, target in enumerate((4_000_000, 2_000_000)):
        encoder.target_bitrate = target
        frame.pts, frame.time_base = index, Fraction(1, 30)
        assert encoder.encode(frame)[0]
        assert encoder.codec.bit_rate == target
        assert encoder.codec.max_bit_rate == target
        assert encoder.preset == 'medium'
