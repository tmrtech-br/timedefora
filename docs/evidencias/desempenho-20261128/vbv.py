"""Estresse sintético do VBV, sem console. Movimento e cortes idênticos por rodada."""
import argparse
import json
import sys
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
from aiortc.codecs.h264 import h264_depayload
from aiortc.rtcrtpparameters import RTCRtpCodecParameters

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'agent'))
from consoleagent.video_encoder import encoder_for


def run(limited):
    codec = RTCRtpCodecParameters(mimeType='video/H264', clockRate=90000)
    options = {'limit_bitrate': True} if limited else {}
    encoder = encoder_for(codec, 4000, **options)
    encoder.target_bitrate = 4_000_000
    rng = np.random.default_rng(21)
    scene = rng.integers(16, 236, (1080, 1280), dtype=np.uint8)
    sizes, keyframes = [], []
    for index in range(330):
        if index in (30, 150):
            scene = rng.integers(16, 236, (1080, 1280), dtype=np.uint8)
        pixels = np.roll(scene, index * 13, axis=1) if index >= 30 else np.full_like(scene, 128)
        frame = av.VideoFrame.from_ndarray(pixels, format='yuv420p')
        frame.pts, frame.time_base = index, Fraction(1, 30)
        payloads, _ = encoder.encode(frame, index in (0, 30, 150))
        size = sum(map(len, payloads))
        sizes.append(size)
        if any(p.startswith(b'\x00\x00\x00\x01\x65') for p in map(h264_depayload, payloads)):
            keyframes.append(size)
    def peak(window):
        return round(max(sum(sizes[i:i + window]) for i in range(len(sizes) - window + 1))
                     * 8 * 30 / window / 1e6, 3)
    return {'vbv': limited, 'pico_1s_mbps': peak(30), 'pico_10s_mbps': peak(300),
            'quadros_chave_max_kb': round(max(keyframes, default=0) / 1000, 2)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit', action='store_true')
    print(json.dumps(run(parser.parse_args().limit)))
