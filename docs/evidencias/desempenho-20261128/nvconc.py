"""Ensaio de concorrência com arquivo local, um processo por patamar de encoders."""
import argparse
import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bench import FPS, encode_sample, make_encoder, p95, source_frames


def sample_gpu(stop, readings):
    while not stop.is_set():
        try:
            result = subprocess.run(
                ['nvidia-smi', '--query-gpu=memory.used,temperature.gpu,utilization.encoder',
                 '--format=csv,noheader,nounits'], capture_output=True, text=True,
                timeout=3, check=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            for index, line in enumerate(result.stdout.splitlines()):
                values = [part.strip() for part in line.split(',')]
                if len(values) == 3:
                    readings.append({'gpu_index': index, **{
                        key: int(value) if value.isdigit() else None
                        for key, value in zip(('vram_mb', 'temp_c', 'encoder_pct'), values)}})
        except (OSError, subprocess.SubprocessError):
            return
        stop.wait(5)


def run(source, sessions, seconds, kbps, mode):
    stop = threading.Event()
    gpu_stats = []
    gpu = threading.Thread(target=sample_gpu, args=(stop, gpu_stats), daemon=True)
    gpu.start()
    start = time.perf_counter() + 0.5

    def worker():
        encoder = make_encoder(mode, kbps)
        produced, delays = 0, []
        for index in range(FPS * seconds):
            target = start + index / FPS
            delay = target - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            if time.perf_counter() >= start + seconds:
                break
            before = time.perf_counter()
            payloads, _ = encode_sample(encoder, source[index % len(source)], index)
            delays.append((time.perf_counter() - before) * 1000)
            produced += bool(payloads)
        return {'quadros_produzidos': produced, 'fps_produzido': round(produced / seconds, 2),
                'encode_p95_ms': p95(delays), 'encoder_efetivo': encoder.codec.name if encoder.codec else None}

    cpu_start = time.process_time()
    try:
        with ThreadPoolExecutor(max_workers=sessions) as pool:
            jobs = [pool.submit(worker) for _ in range(sessions)]
            results = [job.result() for job in jobs]
    finally:
        stop.set()
        gpu.join(timeout=4)
    return {'tipo': 'carga simulada, sem console ou WebRTC', 'duracao_s': seconds, 'modo': mode,
            'bitrate_alvo_kbps': kbps, 'cpu_threads_equivalentes': round((time.process_time() - cpu_start) / seconds, 3),
            'streams': results, 'gpu_amostras': gpu_stats}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('sessions', type=int, choices=range(1, 17), metavar='1–16')
    parser.add_argument('--seconds', type=int, choices=range(30, 7201), metavar='30–7200', default=60)
    parser.add_argument('--mode', choices=('nvenc', 'qsv'), default='nvenc')
    parser.add_argument('--kbps', type=int, default=4000)
    args = parser.parse_args()
    result = run(source_frames(args.source, 120), args.sessions, args.seconds, args.kbps, args.mode)
    print(json.dumps(result, ensure_ascii=False))
    if any(row['encoder_efetivo'] != f'h264_{args.mode}' for row in result['streams']):
        raise SystemExit('Pelo menos um fluxo não sustentou o encoder de hardware.')


if __name__ == '__main__':
    main()
