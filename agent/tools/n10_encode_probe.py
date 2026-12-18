"""Sondagem isolada de NVENC; não representa o fluxo WebRTC do produto."""
import argparse
import csv
import json
import multiprocessing as mp
import os
import re
import subprocess
import sys
import time
from fractions import Fraction
from pathlib import Path


def percentile(values, fraction):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, max(0, int(len(values) * fraction + 0.999999) - 1))]


def saturated(temperature, used, total):
    return temperature >= 80 or total <= 0 or used / total >= 0.85


def stage_findings(result):
    findings = []
    for item in result.get('workers', []):
        if 'error' in item:
            findings.append('erro de codificação')
            continue
        if item['frames'] / item['elapsed_s'] < result['fps'] * .9:
            findings.append('fps abaixo de 90% do alvo')
        if item['encode_ms_p95'] > 1000 / result['fps']:
            findings.append('encode p95 acima do orçamento por quadro')
    return sorted(set(findings))


def write_report(path, results):
    rows = ['# Sondagem sintética NVENC', '',
            'Mede apenas codificação PyAV de ruído estático; não representa sessões WebRTC,',
            'PS5, decodificação, navegador, rede ou capacidade de produção.', '',
            '| Perfil | Processos | Estado | FPS mínimo | Encode p95 máximo (ms) | Critérios |',
            '|---|---:|---|---:|---:|---|']
    for result in results:
        workers = [w for w in result.get('workers', []) if 'error' not in w]
        fps = min((w['frames'] / w['elapsed_s'] for w in workers), default=0)
        p95 = max((w['encode_ms_p95'] for w in workers), default=0)
        findings = ', '.join(stage_findings(result)) or 'nenhum medido'
        rows.append(f"| {result['height']}p{result['fps']} | {result['sessions']} | {result['status']} | {fps:.1f} | {p95:.2f} | {findings} |")
    path.write_text('\n'.join(rows) + '\n', encoding='utf-8')


def gpu_sample():
    fields = 'utilization.gpu,utilization.encoder,utilization.decoder,memory.used,memory.total,temperature.gpu'
    output = subprocess.check_output(['nvidia-smi', '--query-gpu=' + fields,
                                     '--format=csv,noheader,nounits'], text=True, timeout=5)
    rows = output.strip().splitlines()
    if len(rows) != 1:
        raise RuntimeError('A sondagem exige exatamente uma GPU NVIDIA')
    return [float(x.strip()) for x in rows[0].split(',')]


def only_own_encoders(encoder_pids, own_pids):
    return all(pid > 0 and pid in own_pids for pid in encoder_pids)


def agent_log_active(text):
    active = 0
    for line in text.splitlines():
        match = re.search(r'event=(connection\.start|remoteplay\.session_start|webrtc\.session_start|stream\.started|connection\.stop_finished|stop\.finished|remoteplay\.session_stop)\b', line, re.I)
        if not match:
            continue
        event = match.group(1).lower()
        if event in ('connection.stop_finished', 'stop.finished', 'remoteplay.session_stop'):
            if re.search(r'result=(failed|refused|error)\b', line, re.I):
                continue
            active = max(0, active - 1)
        else:
            active += 1
    return active > 0


def host_safe():
    import psutil
    import pynvml
    sys.path.insert(0, 'E:/LocadoraOnline/_orchestrator')
    import telemetry
    data = telemetry.collect_sample()
    production = data.get('production', {})
    logs = production.get('consoleagent_logs', {})
    log_dir = Path(os.environ['LOCALAPPDATA']) / 'Timedefora' / 'logs'
    candidates = sorted((p for p in log_dir.glob('agent-*.log') if not p.name.endswith(('.out.log', '.err.log'))),
                        key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates or not logs.get('log_found'):
        return False
    if agent_log_active(candidates[0].read_text(encoding='utf-8', errors='replace')):
        return False
    if production.get('active_consoles_estimate') != 0 or production.get('consoleagent_udp_sockets', 0) >= 2:
        return False
    own_pids = {os.getpid()} | {p.pid for p in psutil.Process().children(recursive=True)}
    pynvml.nvmlInit()
    try:
        if pynvml.nvmlDeviceGetCount() != 1:
            return False
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        sessions = pynvml.nvmlDeviceGetEncoderSessions(handle)
        if not only_own_encoders([s.pid for s in sessions], own_pids):
            return False
        if data.get('gpu', {}).get('nvenc_sessions') != len(sessions):
            return False
    finally:
        pynvml.nvmlShutdown()
    # Preserve every resource threshold. Remove only sessions proven to belong
    # to this process tree from the derived game-session estimate.
    data['production']['active_game_sessions'] = 0
    verdict = telemetry.classify_pressure(data)
    return verdict['pressure_level'] == 'normal' and verdict['allow_heavy_ops'] is True


def worker(width, height, fps, seconds, stop, results):
    import av
    import numpy as np
    try:
        codec = av.CodecContext.create('h264_nvenc', 'w')
        codec.width, codec.height, codec.pix_fmt = width, height, 'yuv420p'
        codec.time_base, codec.framerate = Fraction(1, fps), Fraction(fps, 1)
        codec.bit_rate = 8_000_000
        codec.options = {'preset': 'p4', 'tune': 'll', 'bf': '0'}
        codec.open()
        rng = np.random.default_rng(1234)
        pixels = rng.integers(16, 235, (height * 3 // 2, width), dtype=np.uint8)
        start = time.monotonic()
        samples, count, byte_count = [], 0, 0
        while not stop.is_set() and time.monotonic() - start < seconds:
            deadline = start + count / fps
            delay = deadline - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            pixels[0, :16] = count % 219 + 16
            frame = av.VideoFrame.from_ndarray(pixels, format='yuv420p')
            frame.pts = count
            frame.time_base = Fraction(1, fps)
            before = time.perf_counter()
            packets = codec.encode(frame)
            samples.append((time.perf_counter() - before) * 1000)
            byte_count += sum(p.size for p in packets)
            count += 1
        byte_count += sum(p.size for p in codec.encode(None))
        results.put({'frames': count, 'elapsed_s': time.monotonic() - start,
                     'encode_ms_p95': percentile(samples, .95), 'bytes': byte_count})
    except Exception as exc:
        results.put({'error': repr(exc)})
        stop.set()


def run_stage(width, height, fps, count, seconds):
    import psutil
    started = time.monotonic()
    stop, queue = mp.Event(), mp.Queue()
    processes = [mp.Process(target=worker, args=(width, height, fps, seconds, stop, queue)) for _ in range(count)]
    samples, errors = [], []
    before = gpu_sample()
    if saturated(before[5], before[3], before[4]) or not host_safe():
        return {'status': 'parado_previo', 'gpu_inicial': before}
    for process in processes:
        process.start()
    try:
        while any(p.is_alive() for p in processes):
            gpu = gpu_sample()
            cpu = psutil.cpu_percent(interval=0.5)
            samples.append({'time': time.time(), 'gpu': gpu, 'cpu_total_pct': cpu})
            if saturated(gpu[5], gpu[3], gpu[4]):
                errors.append('limite de temperatura ou VRAM'); stop.set()
            if not host_safe() and any(p.is_alive() for p in processes):
                errors.append('proteção do host ou sessão ativa'); stop.set()
            if time.monotonic() - started > seconds + 30:
                errors.append('timeout'); stop.set(); break
    except Exception as exc:
        errors.append(repr(exc)); stop.set()
    finally:
        for process in processes:
            process.join(timeout=10)
            if process.is_alive():
                process.terminate(); process.join()
                errors.append('processo não encerrou')
    results = []
    for _ in processes:
        try:
            results.append(queue.get(timeout=2))
        except Exception:
            errors.append('resultado ausente')
    errors.extend(result['error'] for result in results if 'error' in result)
    return {'status': 'erro' if errors else 'ok', 'errors': errors, 'samples': samples, 'workers': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--seconds', type=int, default=10)
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error('seconds deve ser positivo')
    args.output.mkdir(parents=True, exist_ok=True)
    results = []
    for width, height in [(1280, 720), (1920, 1080)]:
        for fps in (30, 60):
            for count in range(1, 6):
                result = run_stage(width, height, fps, count, args.seconds)
                result.update(width=width, height=height, fps=fps, sessions=count)
                results.append(result)
                write_report(args.output / 'relatorio.md', results)
                name = f'nvenc-{height}p{fps}-{count}'
                (args.output / (name + '.json')).write_text(json.dumps(result, indent=2), encoding='utf-8')
                with (args.output / (name + '.csv')).open('w', newline='', encoding='utf-8') as f:
                    writer = csv.writer(f)
                    writer.writerow(['time', 'gpu_pct', 'nvenc_pct', 'nvdec_pct', 'vram_used_mib', 'vram_total_mib', 'temp_c', 'cpu_pct'])
                    writer.writerows([s['time'], *s['gpu'], s['cpu_total_pct']] for s in result.get('samples', []))
                print(name, result['status'], flush=True)
                if result['status'] != 'ok':
                    return 1
    return 0


if __name__ == '__main__':
    mp.freeze_support()
    raise SystemExit(main())
