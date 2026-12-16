"""#363: N sessoes NVENC simultaneas (1080p30 ou 720p60), 100% offline (cena sintetica).

Mede latencia de encode por quadro, vazao e uso de GPU/NVENC (nvidia-smi). Nao abre
sessao real nem toca no PS5. Recusa rodar se a GPU do host ja estiver ocupada
(jogadores). Ex.: py tools/bench_card363_sessions.py --sessions 5 --seconds 10 --output out.json
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import json
import math
from pathlib import Path
import subprocess
import threading
import time

import av
from bench_h264_offline import synthetic, resize

PROFILES = {'1080p30': (1920, 1080, 30, 8_000_000), '720p60': (1280, 720, 60, 6_000_000)}


def gpu_sample():
    try:
        out = subprocess.run(['nvidia-smi', '--query-gpu=utilization.gpu,utilization.encoder,memory.used',
                              '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=3)
        gpu, enc, mem = (float(v) for v in out.stdout.splitlines()[0].split(','))
        return dict(gpu_pct=gpu, nvenc_pct=enc, vram_mib=mem)
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None


def pct(values, p):
    values = sorted(values)
    return values[math.ceil(len(values) * p / 100) - 1] * 1000 if values else None


def worker(profile, frames, seconds, gate):
    width, height, fps, bitrate = PROFILES[profile]
    codec = av.CodecContext.create('h264_nvenc', 'w')
    codec.width, codec.height, codec.pix_fmt = width, height, 'nv12'
    codec.framerate, codec.time_base = Fraction(fps), Fraction(1, fps)
    codec.bit_rate, codec.gop_size, codec.max_b_frames = bitrate, 60, 0
    codec.options = {'profile': 'main', 'level': '4.0', 'preset': 'p5', 'tune': 'ull', 'rc': 'cbr',
                     'zerolatency': '1', 'rc-lookahead': '0', 'delay': '0', 'spatial-aq': '1',
                     'maxrate': str(bitrate), 'bufsize': str(bitrate), 'forced-idr': '1'}
    codec.open()
    gate.wait(timeout=30)
    start, index, wall, late, size = time.monotonic(), 0, [], 0, 0
    while time.monotonic() - start < seconds:
        due = start + index / fps
        wait = due - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        frame = frames[index % len(frames)]
        frame.pts, frame.time_base = index, Fraction(1, fps)
        begin = time.perf_counter()
        size += sum(p.size for p in codec.encode(frame))
        took = time.perf_counter() - begin
        wall.append(took)
        late += time.monotonic() > due + 1 / fps
        index += 1
    elapsed = time.monotonic() - start
    return dict(frames=index, fps=index / elapsed, late=late, mbps=size * 8 / elapsed / 1e6, wall=wall)


def run(sessions, profile, seconds, frames):
    gate, samples, stop = threading.Barrier(sessions + 1), [], threading.Event()
    def sampler():
        gate.wait(timeout=30)
        while not stop.wait(1.0):
            sample = gpu_sample()
            if sample:
                samples.append(sample)
    thread = threading.Thread(target=sampler, daemon=True)
    thread.start()
    with ThreadPoolExecutor(max_workers=sessions) as pool:
        results = [f.result() for f in [pool.submit(worker, profile, frames, seconds, gate) for _ in range(sessions)]]
    stop.set()
    thread.join(2)
    wall = [v for r in results for v in r['wall']]
    peak = lambda key: max((s[key] for s in samples), default=None)
    return dict(sessoes=sessions, perfil=profile, segundos=seconds,
                fps_por_sessao=[round(r['fps'], 2) for r in results],
                mbps_por_sessao=[round(r['mbps'], 2) for r in results],
                quadros_atrasados=sum(r['late'] for r in results),
                encode_p50_ms=pct(wall, 50), encode_p95_ms=pct(wall, 95), encode_p99_ms=pct(wall, 99),
                gpu_pico_pct=peak('gpu_pct'), nvenc_pico_pct=peak('nvenc_pct'), vram_pico_mib=peak('vram_mib'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sessions', type=int, default=5, choices=range(1, 7))
    parser.add_argument('--profile', choices=sorted(PROFILES), default='1080p30')
    parser.add_argument('--seconds', type=float, default=10)
    parser.add_argument('--max-busy-gpu', type=float, default=50, help='aborta se GPU > N%% no inicio')
    parser.add_argument('--max-busy-nvenc', type=float, default=30)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or not 1 <= args.seconds <= 60:
        parser.error('seconds deve estar entre 1 e 60')
    before = gpu_sample()
    if before is None:
        parser.error('nvidia-smi indisponivel: sem como proteger sessoes de jogadores')
    if before['gpu_pct'] > args.max_busy_gpu or before['nvenc_pct'] > args.max_busy_nvenc:
        parser.error(f'GPU ocupada ({before}); nao rodar com jogadores ativos')
    width, height = PROFILES[args.profile][:2]
    frames = [resize(synthetic(i * 11), width, height).reformat(format='nv12') for i in range(8)]
    result = dict(antes=before, **run(args.sessions, args.profile, args.seconds, frames))
    text = json.dumps(result, indent=2)
    print(text)
    if args.output:
        args.output.write_text(text, encoding='utf-8')


if __name__ == '__main__':
    main()
