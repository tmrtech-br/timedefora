import fractions, time, av, numpy as np
W, H = 1280, 720
rng = np.random.default_rng(1)
base = rng.integers(0, 256, (H // 8 + 8, W // 8 + 40), np.uint8).repeat(8, 0).repeat(8, 1)
frames = []
for i in range(90):
    yuv = np.full((H * 3 // 2, W), 128, np.uint8)
    yuv[:H] = base[:H, (i * 3) % 300:(i * 3) % 300 + W] // 2 + rng.integers(0, 24, (H, W), np.uint8) + 40
    frames.append(av.VideoFrame.from_ndarray(yuv, format='yuv420p'))
def new():
    c = av.CodecContext.create('h264_nvenc', 'w')
    c.width, c.height, c.pix_fmt, c.bit_rate, c.max_b_frames = W, H, 'yuv420p', 4_500_000, 0
    c.framerate, c.time_base = fractions.Fraction(30), fractions.Fraction(1, 30)
    c.options = {'preset': 'p1', 'tune': 'ull', 'rc': 'cbr', 'zerolatency': '1', 'delay': '0'}
    return c
encs, pts = [], 0
for n in range(1, 17):
    try:
        e = new(); f = frames[0]; f.pts, f.time_base = 0, fractions.Fraction(1, 30); e.encode(f); encs.append(e)
    except Exception as ex:
        print(f'sessão {n} recusada: {str(ex)[:120]}'); break
    if n in (2, 4, 6, 8, 10, 12, 16):
        c0, t0 = time.process_time(), time.perf_counter()
        for k in range(150):
            d = t0 + k / 30 - time.perf_counter()
            if d > 0: time.sleep(d)
            pts += 1
            for x in encs:
                f = frames[pts % 90]; f.pts = pts; x.encode(f)
        wall = time.perf_counter() - t0
        print(f'{n:2} codificadores: {150 / wall:4.1f} fps cada (alvo 30) | CPU {(time.process_time() - c0) / wall:4.2f} thread(s) no total', flush=True)
print('abertos ao mesmo tempo:', len(encs))
