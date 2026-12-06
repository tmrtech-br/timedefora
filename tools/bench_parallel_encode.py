"""Offline parallel 720p30 libx264; safe smoke: --max-n 2 --seconds .5 --smoke."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import json
import math
from pathlib import Path
import threading
import time

import av
import psutil
from bench_h264_offline import synthetic, resize


def percentiles(values, prefix):
    values = sorted(values)
    return {f'{prefix}_p{p}_ms': values[math.ceil(len(values) * p / 100) - 1] * 1000
            if values else None for p in (50, 95, 99)}


def worker(frames, seconds, paced, gate, deadline):
    codec = av.CodecContext.create('libx264', 'w')
    codec.width, codec.height, codec.pix_fmt = 1280, 720, 'yuv420p'
    codec.time_base, codec.framerate = Fraction(1, 30), Fraction(30, 1)
    codec.bit_rate = 4_000_000
    codec.options = {'preset': 'veryfast', 'tune': 'zerolatency',
                     'x264-params': 'vbv-maxrate=4000:vbv-bufsize=4000'}
    codec.open()
    gate.wait(timeout=5)
    start = time.monotonic()
    wall, cpu, late, index = [], [], 0, 0
    while time.monotonic() < min(start + seconds, deadline):
        target = start + index / 30
        if paced:
            remaining = target - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
            if time.monotonic() >= min(start + seconds, deadline):
                break
        frame = frames[index % len(frames)]
        frame.pts, frame.time_base = index, Fraction(1, 30)
        begin, cpu_begin = time.perf_counter(), time.thread_time()
        codec.encode(frame)
        cpu.append(time.thread_time() - cpu_begin)
        wall.append(time.perf_counter() - begin)
        if paced and time.monotonic() > target + 1 / 30:
            late += 1
        index += 1
    codec.encode(None)
    return wall, cpu, late, index, time.monotonic() - start


def run(n, seconds, paced, frames, deadline):
    gate = threading.Barrier(n)
    process = psutil.Process()
    before_cpu = sum(process.cpu_times()[:2])
    psutil.cpu_percent()
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=n) as pool:
        futures = [pool.submit(worker, frames[i], seconds, paced, gate, deadline) for i in range(n)]
        results = [f.result() for f in futures]
    elapsed = time.monotonic() - start
    cpu_seconds = sum(process.cpu_times()[:2]) - before_cpu
    wall = [v for result in results for v in result[0]]
    cpu = [v for result in results for v in result[1]]
    return dict(n=n, modo='tempo_real' if paced else 'teto_vazao', parede_s=elapsed,
                quadros_n=sum(r[3] for r in results),
                fps_sustentado_total=sum(r[3] for r in results) / elapsed,
                fps_por_encoder=[r[3] / r[4] for r in results],
                cpu_maquina_pct=psutil.cpu_percent(),
                cpu_processo_pct_da_maquina=cpu_seconds / elapsed * 100 / (psutil.cpu_count() or 1),
                quadros_atrasados_n=sum(r[2] for r in results),
                **percentiles(wall, 'parede_quadro'), **percentiles(cpu, 'cpu_thread_quadro'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--max-n', type=int, default=2, choices=range(1, 7))
    parser.add_argument('--seconds', type=float, default=1)
    parser.add_argument('--smoke', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error('seconds deve ser finito e positivo')
    if args.smoke and (args.max_n > 2 or args.seconds > 1):
        parser.error('smoke exige max-n <= 2 e seconds <= 1')
    start = time.monotonic()
    deadline = start + 9.5 if args.smoke else math.inf
    source = [resize(synthetic(i * 11), 1280, 720) for i in range(8)]
    # Each worker owns frames; conversion is outside the timed encoding.
    frames = [[av.VideoFrame.from_ndarray(f.to_ndarray(format='yuv420p'), format='yuv420p')
               for f in source] for _ in range(args.max_n)]
    rows = []
    for n in range(1, args.max_n + 1):
        for paced in (True, False):
            if time.monotonic() >= deadline:
                raise RuntimeError('Smoke excedeu o orcamento antes de concluir os cenarios')
            rows.append(run(n, args.seconds, paced, frames, deadline))
    output = json.dumps(dict(schema_version=1, duracao_total_s=time.monotonic() - start, rows=rows), indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(output, encoding='utf-8')
    print(output)


if __name__ == '__main__':
    main()
