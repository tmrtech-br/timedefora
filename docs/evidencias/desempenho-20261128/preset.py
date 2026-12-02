"""Custo de decodificar e codificar 720p30 neste PC. Imagem sintética em movimento: serve para comparar, não é jogo real."""
import fractions
import sys
import time

import av
import numpy as np
from aiortc.codecs.h264 import H264Encoder
from aiortc.codecs.vpx import Vp8Encoder

W, H, FPS, N, KBPS = 1280, 720, 30, 300, 4500
rng = np.random.default_rng(1)
big = rng.integers(0, 256, (H // 8 + 40, W // 8 + 80), np.uint8).repeat(8, 0).repeat(8, 1)


def make(i):
    y = big[(i * 3) % 300:(i * 3) % 300 + H, (i * 7) % 600:(i * 7) % 600 + W]
    y = (y // 2 + rng.integers(0, 24, (H, W), np.uint8) + 40).astype(np.uint8)
    yuv = np.full((H * 3 // 2, W), 128, np.uint8)
    yuv[:H] = y
    f = av.VideoFrame.from_ndarray(yuv, format='yuv420p')
    f.pts, f.time_base = i, fractions.Fraction(1, FPS)
    return f


frames = [make(i) for i in range(N)]


def encoder(name, opts):
    c = av.CodecContext.create(name, 'w')
    c.width, c.height, c.pix_fmt, c.bit_rate = W, H, 'yuv420p', KBPS * 1000
    c.framerate, c.time_base = fractions.Fraction(FPS, 1), fractions.Fraction(1, FPS)
    c.options, c.max_b_frames, c.gop_size = opts, 0, 60
    return c


def measure(label, items, fn, paced):
    fn(items[0])
    c0, t0 = time.process_time(), time.perf_counter()
    for n, x in enumerate(items[1:], 1):
        if paced:                       # no ritmo real: threads ociosas girando também entram na conta
            d = t0 + n / FPS - time.perf_counter()
            if d > 0:
                time.sleep(d)
        fn(x)
    cpu, wall = time.process_time() - c0, time.perf_counter() - t0
    k = len(items) - 1
    print(f'{label:46} CPU {1000 * cpu / k:6.2f} ms/quadro = {cpu / k * FPS:4.2f} thread(s) a 30 fps'
          + ('' if paced else f' | máx {k / wall:5.0f} fps'), flush=True)


for f in frames:
    f.pict_type = av.video.frame.PictureType.NONE
for preset in (None, 'veryfast', 'superfast', 'ultrafast'):
    opts = {'level': '31', 'tune': 'zerolatency'}
    if preset:
        opts['preset'] = preset
    c = encoder('libx264', opts)
    c.bit_rate, c.profile = 3_000_000, 'Baseline'
    size = [0]
    def run(f):
        size[0] += sum(len(bytes(p)) for p in c.encode(f))
    measure(f'libx264 preset {preset or "(nenhum = medium, atual)"}', frames, run, True)
    print(f'{"":46} saída {size[0] * 8 / (N / FPS) / 1e6:.2f} Mbps', flush=True)
