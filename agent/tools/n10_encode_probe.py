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
    return temperature >= 83 or total <= 0 or used / total >= 0.90


def event(kind, rule, value, limit):
    return {'class': kind, 'rule': rule, 'value': value, 'limit': limit}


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


def classify_verdict(verdict):
    if verdict['pressure_level'] == 'normal' and verdict['allow_heavy_ops'] is True:
        return None
    reasons = verdict.get('reasons', [])
    load_only = bool(reasons) and all(str(reason).lower().startswith(('cpu ', 'nvenc ', 'fps nvenc ', 'latencia nvenc ')) for reason in reasons)
    limits = {'cpu ': 68.0, 'nvenc ': 60.0, 'fps nvenc ': 28.0, 'latencia nvenc ': 25000.0}
    details = []
    for reason in reasons:
        lower = str(reason).lower()
        threshold = next((limit for prefix, limit in limits.items() if lower.startswith(prefix)), None)
        number = re.search(r'([-+]?\d+(?:\.\d+)?)\s*(?:%|fps|us)', lower)
        details.append({'regra': str(reason).split(':')[0], 'valor': float(number.group(1)) if number else None,
                        'limite': threshold})
    return event('saturacao' if load_only else 'seguranca', 'pressao_host',
                 {'nivel': verdict['pressure_level'], 'motivos': reasons, 'detalhes': details}, 'normal')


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


def host_check():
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
        return event('seguranca', 'log_agente_disponivel', False, True)
    if agent_log_active(candidates[0].read_text(encoding='utf-8', errors='replace')):
        return event('seguranca', 'sessao_agente_log', True, False)
    if production.get('active_consoles_estimate') != 0 or production.get('consoleagent_udp_sockets', 0) >= 2:
        return event('seguranca', 'sessao_agente_telemetria', production.get('active_consoles_estimate'), 0)
    own_pids = {os.getpid()} | {p.pid for p in psutil.Process().children(recursive=True)}
    pynvml.nvmlInit()
    try:
        if pynvml.nvmlDeviceGetCount() != 1:
            return event('seguranca', 'gpu_quantidade', pynvml.nvmlDeviceGetCount(), 1)
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        sessions = pynvml.nvmlDeviceGetEncoderSessions(handle)
        if not only_own_encoders([s.pid for s in sessions], own_pids):
            return event('seguranca', 'nvenc_externo', len([s for s in sessions if s.pid not in own_pids]), 0)
        if data.get('gpu', {}).get('nvenc_sessions') != len(sessions):
            return event('seguranca', 'nvenc_contagem_inconsistente', len(sessions), data.get('gpu', {}).get('nvenc_sessions'))
    finally:
        pynvml.nvmlShutdown()
    # Preserve every resource threshold. Remove only sessions proven to belong
    # to this process tree from the derived game-session estimate.
    data['production']['active_game_sessions'] = 0
    verdict = telemetry.classify_pressure(data)
    return classify_verdict(verdict)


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
        decoder = av.CodecContext.create('h264', 'r')
        rng = np.random.default_rng(1234)
        pixels = rng.integers(16, 235, (height * 3 // 2, width), dtype=np.uint8)
        start = time.monotonic()
        samples, decode_samples, count, byte_count, decoded = [], [], 0, 0, 0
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
            before = time.perf_counter()
            for packet in packets:
                decoded += len(decoder.decode(packet))
            decode_samples.append((time.perf_counter() - before) * 1000)
            count += 1
        for packet in codec.encode(None):
            byte_count += packet.size
            decoded += len(decoder.decode(packet))
        decoded += len(decoder.decode(None))
        results.put({'frames': count, 'elapsed_s': time.monotonic() - start,
                     'encode_ms_p95': percentile(samples, .95), 'decode_ms_p95': percentile(decode_samples, .95),
                     'decoded_frames': decoded, 'bytes': byte_count})
    except Exception as exc:
        results.put({'error': repr(exc)})
        stop.set()


def run_stage(width, height, fps, count, seconds):
    import psutil
    started = time.monotonic()
    stop, queue = mp.Event(), mp.Queue()
    processes = [mp.Process(target=worker, args=(width, height, fps, seconds, stop, queue)) for _ in range(count)]
    samples, errors, events, previous_threads = [], [], [], {}
    try:
        before = gpu_sample()
        precheck = host_check()
    except Exception as exc:
        return {'status': 'abortado', 'events': [event('seguranca', 'falha_guard', repr(exc), 'sem erro')]}
    if before[5] >= 83:
        precheck = event('seguranca', 'gpu_temperatura_c', before[5], '<83')
    elif before[4] <= 0 or before[3] / before[4] >= .9:
        precheck = event('seguranca', 'vram_pct', before[3] / before[4] * 100 if before[4] else None, '<90')
    if psutil.virtual_memory().percent >= 85:
        precheck = event('seguranca', 'ram_pct', psutil.virtual_memory().percent, '<85%')
    if precheck:
        return {'status': 'abortado', 'events': [precheck], 'gpu_inicial': before}
    for process in processes:
        process.start()
    try:
        while any(p.is_alive() for p in processes):
            gpu = gpu_sample()
            cpu = psutil.cpu_percent(interval=0.5)
            now = time.monotonic()
            thread_pct = []
            for process in processes:
                try:
                    for thread in psutil.Process(process.pid).threads():
                        key = (process.pid, thread.id)
                        total = thread.user_time + thread.system_time
                        if key in previous_threads:
                            old_time, old_total = previous_threads[key]
                            if now > old_time:
                                thread_pct.append((total - old_total) * 100 / (now - old_time))
                        previous_threads[key] = (now, total)
                except psutil.Error:
                    pass
            memory = psutil.virtual_memory().percent
            sample = {'time': time.time(), 'gpu': gpu, 'cpu_total_pct': cpu,
                      'ram_pct': memory, 'thread_cpu_max_pct': max(thread_pct, default=None)}
            samples.append(sample)
            check = host_check()
            if gpu[5] >= 83:
                check = event('seguranca', 'gpu_temperatura_c', gpu[5], '<83')
            elif gpu[4] <= 0 or gpu[3] / gpu[4] >= .9:
                check = event('seguranca', 'vram_pct', gpu[3] / gpu[4] * 100 if gpu[4] else None, '<90')
            elif memory >= 85:
                check = event('seguranca', 'ram_pct', memory, '<85')
            if check and any(p.is_alive() for p in processes):
                check['time'] = sample['time']
                events.append(check); stop.set()
            if time.monotonic() - started > seconds + 30:
                events.append(event('seguranca', 'timeout_s', time.monotonic() - started, seconds + 30)); stop.set(); break
    except Exception as exc:
        events.append(event('seguranca', 'falha_guard', repr(exc), 'sem erro')); stop.set()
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
    for result in results:
        if 'error' not in result and result['encode_ms_p95'] > 1000 / fps:
            events.append(event('saturacao', 'encode_p95_ms', result['encode_ms_p95'], 1000 / fps))
        if 'error' not in result and result['frames'] / result['elapsed_s'] < fps * .9 and not events:
            events.append(event('saturacao', 'fps', result['frames'] / result['elapsed_s'], fps * .9))
        if 'error' not in result and result['decoded_frames'] < result['frames'] * .9:
            events.append(event('saturacao', 'quadros_decodificados', result['decoded_frames'], result['frames'] * .9))
    for error in errors:
        events.append(event('seguranca', 'erro_execucao', error, 'sem erro'))
    status = 'abortado' if errors or any(e['class'] == 'seguranca' for e in events) else 'saturado' if events else 'ok'
    return {'status': status, 'errors': errors, 'events': events, 'samples': samples, 'workers': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--seconds', type=int, default=10)
    parser.add_argument('--profile', choices=['720p30', '720p60', '1080p30', '1080p60'], action='append')
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error('seconds deve ser positivo')
    args.output.mkdir(parents=True, exist_ok=True)
    results = []
    for width, height in [(1280, 720), (1920, 1080)]:
        for fps in (30, 60):
            if args.profile and f'{height}p{fps}' not in args.profile:
                continue
            for count in range(1, 6):
                result = run_stage(width, height, fps, count, args.seconds)
                result.update(width=width, height=height, fps=fps, sessions=count)
                results.append(result)
                write_report(args.output / 'relatorio.md', results)
                name = f'nvenc-{height}p{fps}-{count}'
                (args.output / (name + '.json')).write_text(json.dumps(result, indent=2), encoding='utf-8')
                with (args.output / (name + '.csv')).open('w', newline='', encoding='utf-8') as f:
                    writer = csv.writer(f)
                    writer.writerow(['time', 'gpu_pct', 'nvenc_pct', 'nvdec_pct', 'vram_used_mib', 'vram_total_mib', 'temp_c', 'cpu_pct', 'ram_pct', 'thread_cpu_max_pct', 'eventos'])
                    for s in result.get('samples', []):
                        relevant = [e for e in result.get('events', []) if e.get('time') == s['time']]
                        writer.writerow([s['time'], *s['gpu'], s['cpu_total_pct'], s['ram_pct'], s['thread_cpu_max_pct'], json.dumps(relevant)])
                    for e in result.get('events', []):
                        if 'time' not in e:
                            writer.writerow([''] * 10 + [json.dumps(e)])
                print(name, result['status'], flush=True)
                if result['status'] == 'abortado':
                    return 1
                if result['status'] == 'saturado':
                    break
    return 0


if __name__ == '__main__':
    mp.freeze_support()
    raise SystemExit(main())
