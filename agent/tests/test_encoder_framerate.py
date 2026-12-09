"""MEL-0135: a taxa nominal do encoder acompanha a cadência real (30 nominal com 60 quadros/s dobrava o bitrate)."""
from fractions import Fraction

import av
import numpy as np
from aiortc import RTCRtpCodecParameters

from consoleagent.video_encoder import encoder_for

CODEC = RTCRtpCodecParameters(mimeType='video/H264', clockRate=90000,
                              parameters={'profile-level-id': '42001f', 'packetization-mode': '1'})


def frames(count, step):
    base = np.random.default_rng(1).integers(0, 255, (360, 640, 3), dtype=np.uint8)
    for i in range(count):
        f = av.VideoFrame.from_ndarray(np.roll(base, i * 7, axis=1), format='rgb24').reformat(format='yuv420p')
        f.pts, f.time_base = i * step, Fraction(1, 90000)
        yield f


def encode(encoder, count, step):
    total = 0
    for f in frames(count, step):
        payloads, _ = encoder.encode(f)
        total += sum(len(p) for p in payloads)
    return total


def test_default_keeps_30_nominal():
    enc = encoder_for(CODEC, 4000, preset='veryfast')
    encode(enc, 3, 1500)
    assert enc.codec.framerate == 30


def test_source_60_opens_60_nominal_with_level_32():
    enc = encoder_for(CODEC, 4000, preset='veryfast', frame_rate_source=lambda: 60)
    encode(enc, 3, 1500)
    assert enc.codec.framerate == 60


def test_bitrate_effective_matches_between_30_and_60():
    seconds = 4
    a = encoder_for(CODEC, 2000, preset='veryfast', frame_rate_source=lambda: 30)
    b = encoder_for(CODEC, 2000, preset='veryfast', frame_rate_source=lambda: 60)
    bits_30 = encode(a, 30 * seconds, 3000) * 8
    bits_60 = encode(b, 60 * seconds, 1500) * 8
    assert 0.6 < bits_60 / bits_30 < 1.4          # antes da correção: ~2x


def test_rate_change_recreates_context_once():
    rate = [60]
    enc = encoder_for(CODEC, 4000, preset='veryfast', frame_rate_source=lambda: rate[0])
    encode(enc, 3, 1500)
    first = enc.codec
    encode(enc, 3, 1500)
    assert enc.codec is first
    rate[0] = 30
    encode(enc, 3, 3000)
    assert enc.codec is not first and enc.codec.framerate == 30


def test_bad_source_falls_back_to_30():
    enc = encoder_for(CODEC, 4000, preset='veryfast', frame_rate_source=lambda: None)
    encode(enc, 3, 3000)
    assert enc.codec.framerate == 30
