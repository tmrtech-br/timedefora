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


src = encoder('libx264', {'preset': 'veryfast', 'tune': 'zerolatency'})
packets = [bytes(p) for f in frames for p in src.encode(f)]
for f in frames:
    f.pict_type = av.video.frame.PictureType.NONE

for paced in (False, True):
    print('--- no ritmo de 30 fps ---' if paced else '--- velocidade máxima ---')
    for name in ('h264', 'h264_cuvid'):
        try:
            d = av.CodecContext.create(name, 'r')
            if name == 'h264':
                d.thread_type = 'AUTO'
            measure(f'decodificar {name}' + (' (CPU, atual)' if name == 'h264' else ' (GTX 1650)'),
                    packets, lambda b: d.decode(av.Packet(b)), paced)
        except Exception as e:
            print(name, 'falhou:', e)
    for label, enc in (('codificar VP8 do aiortc (CPU, atual)', Vp8Encoder()), ('codificar H.264 do aiortc (CPU, atual)', H264Encoder())):
        enc.target_bitrate = KBPS * 1000 if 'VP8' in label else 3_000_000
        measure(label, frames, lambda f: enc.encode(f), paced)
    for name, opts in (('h264_nvenc', {'preset': 'p1', 'tune': 'ull', 'rc': 'cbr', 'zerolatency': '1', 'delay': '0'}),
                       ('h264_qsv', {'preset': 'veryfast', 'async_depth': '1', 'low_delay_brc': '1'})):
        try:
            c = encoder(name, opts)
            if name == 'h264_qsv':
                c.pix_fmt = 'nv12'
                nv = [f.reformat(format='nv12') for f in frames]
                for i, f in enumerate(nv):
                    f.pts, f.time_base = i, fractions.Fraction(1, FPS)
                measure(f'codificar {name} (Intel UHD)', nv, lambda f: c.encode(f), paced)
            else:
                measure(f'codificar {name} (GTX 1650)', frames, lambda f: c.encode(f), paced)
        except Exception as e:
            print(name, 'falhou:', str(e)[:200])
