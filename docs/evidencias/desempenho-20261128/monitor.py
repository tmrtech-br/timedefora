"""Coletor somente leitura: PC, processos do LocaPlay, GPU e atraso de resposta do agente.

Uso: python monitor.py <saida.jsonl> <arquivo_de_parada> [intervalo_s] [max_min] [pid_agente] [pid_api] [log_agente]
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import psutil

out_path, stop_path = sys.argv[1], sys.argv[2]
interval = float(sys.argv[3]) if len(sys.argv) > 3 else 2.0
max_seconds = 60 * float(sys.argv[4] if len(sys.argv) > 4 else 120)
NOWIN = 0x08000000
SELF = os.getpid()
AGENT_PID = int(sys.argv[5]) if len(sys.argv) > 5 else None
API_PID = int(sys.argv[6]) if len(sys.argv) > 6 else None
METRICS_LOG = sys.argv[7] if len(sys.argv) > 7 else None
METRICS_FIELDS = frozenset(('stream_id', 'codec', 'perfil_nivel', 'encoder', 'preset', 'decoder', 'resolucao',
                            'fps_recebido', 'fps_enviado', 'bitrate_alvo_bps', 'bitrate_efetivo_bps', 'encode_media_ms',
                            'encode_p95_ms', 'quadros_sem_payload', 'rota_ice', 'aparelho', 'limite_taxa', 'ctr_nativo',
                            'encoder_recriacoes', 'encoder_recriacoes_por_min', 'encoder_recriacoes_total',
                            'idrs_forcados', 'idrs_forcados_por_min', 'idrs_forcados_total', 'encoder_recriacoes_motivos',
                            'rede_relatorios', 'rede_pacotes_perdidos', 'rede_perda_max_pct', 'rede_jitter_max_ms',
                            'rede_rtt_ms', 'pedidos_quadro_chave', 'reenvios_pedidos', 'reenvios_pacotes',
                            'banda_estimada_min_bps', 'banda_estimada_ultima_bps', 'rtcp_silencio_max_s'))


def role(p, name):
    name = name.lower()
    if p.pid == SELF:
        return 'monitor'
    if p.pid == AGENT_PID:
        return 'agente'
    if p.pid == API_PID:
        return 'api'
    if name.startswith('cloudflared'):
        return 'tunel'
    if name.startswith('chiaki'):
        return 'chiaki'
    if name.startswith(('chrome', 'msedge', 'firefox', 'brave', 'opera')):
        return 'navegador'
    if name.startswith(('code.exe', 'claude')):
        return 'vscode_claude'
    return None


def media_rows(source):
    if source is None:
        return []
    rows = []
    for line in source:
        _, marker, payload = line.partition('video_metrics ')
        if marker:
            try:
                row = json.loads(payload)
                if isinstance(row, dict) and row.keys() <= METRICS_FIELDS:
                    rows.append(row)
            except ValueError:
                continue
    return rows


def gpu():
    try:
        r = subprocess.run(['nvidia-smi', '--query-gpu=utilization.gpu,utilization.encoder,utilization.decoder,memory.used,'
                            'temperature.gpu,power.draw', '--format=csv,noheader,nounits'],
                           capture_output=True, text=True, timeout=5, creationflags=NOWIN)
        v = [x.strip() for x in r.stdout.strip().split(',')]
        keys = ('gpu', 'enc', 'dec', 'mem_mb', 'temp_c', 'watts')
        return {k: float(x) if x.replace('.', '', 1).isdigit() else None for k, x in zip(keys, v)}
    except Exception:
        return None


def agent_latency_ms():
    t = time.perf_counter()
    try:
        urllib.request.urlopen('http://127.0.0.1:8765/', timeout=5).read()
    except urllib.error.HTTPError:
        pass
    except Exception:
        return None
    return round((time.perf_counter() - t) * 1000, 1)


slow = {'cpu_perf_pct': None}


def slow_loop():
    # % do clock nominal (abaixo de 100 sob carga = limitação térmica/energia). Classe WMI não depende do idioma.
    cmd = ("(Get-CimInstance Win32_PerfFormattedData_Counters_ProcessorInformation -Filter \"Name='_Total'\")"
           '.PercentProcessorPerformance')
    while True:
        try:
            r = subprocess.run(['powershell', '-NoProfile', '-Command', cmd], capture_output=True, text=True,
                               timeout=15, creationflags=NOWIN)
            slow['cpu_perf_pct'] = int(r.stdout.strip())
        except Exception:
            slow['cpu_perf_pct'] = None
        time.sleep(15)


threading.Thread(target=slow_loop, daemon=True).start()
procs, threads_prev, info = {}, {}, {}
net_prev, t_prev = psutil.net_io_counters(pernic=True), time.monotonic()
psutil.cpu_percent(percpu=True)
start = time.monotonic()
ncpu = psutil.cpu_count()

from contextlib import ExitStack

with ExitStack() as files:
    source = files.enter_context(open(METRICS_LOG, encoding='utf-8', errors='replace')) if METRICS_LOG else None
    if source:
        source.seek(0, os.SEEK_END)
    out = files.enter_context(open(out_path, 'a', encoding='utf-8'))
    while not os.path.exists(stop_path) and time.monotonic() - start < max_seconds:
        time.sleep(interval)
        now = time.monotonic()
        dt, t_prev = now - t_prev, now
        cores = psutil.cpu_percent(percpu=True)
        roles, others, seen = {}, {}, set()
        hot_threads = []
        for p in psutil.process_iter():
            if p.pid == 0:
                continue
            try:
                q = procs.get(p.pid)
                if q is None or q != p:
                    procs[p.pid] = q = p
                    nm = p.name()
                    info[p.pid] = (nm, role(p, nm))
                    q.cpu_percent()
                    cpu = 0.0
                else:
                    cpu = q.cpu_percent()      # 100 = um núcleo lógico inteiro
                seen.add(p.pid)
                nm, k = info[p.pid]
                if k:
                    rss = q.memory_info().rss / 2**20
                    e = roles.setdefault(k, {'cpu_cores': 0.0, 'rss_mb': 0.0, 'threads': 0, 'procs': 0})
                    e['cpu_cores'] += cpu / 100
                    e['rss_mb'] += rss
                    e['threads'] += q.num_threads()
                    e['procs'] += 1
                    if k == 'agente':
                        for th in q.threads():
                            total = th.user_time + th.system_time
                            prev = threads_prev.get(th.id)
                            threads_prev[th.id] = total
                            if prev is not None:
                                hot_threads.append(round(100 * (total - prev) / dt, 1))
                else:
                    others[nm] = others.get(nm, 0) + cpu / 100
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                pass
        for pid in [x for x in procs if x not in seen]:
            procs.pop(pid, None)
        net = psutil.net_io_counters(pernic=True)
        nics = {}
        for name, c in net.items():
            old = net_prev.get(name)
            if old and 'loopback' not in name.lower():
                rx = (c.bytes_recv - old.bytes_recv) * 8 / dt / 1e6
                tx = (c.bytes_sent - old.bytes_sent) * 8 / dt / 1e6
                if rx + tx > 0.05:
                    nics[name] = {'rx_mbps': round(rx, 2), 'tx_mbps': round(tx, 2),
                                  'err': c.errin + c.errout - old.errin - old.errout,
                                  'drop': c.dropin + c.dropout - old.dropin - old.dropout}
        net_prev = net
        vm = psutil.virtual_memory()
        bat = psutil.sensors_battery()
        for e in roles.values():
            e['cpu_cores'], e['rss_mb'] = round(e['cpu_cores'], 2), round(e['rss_mb'])
        row = {'ts': time.strftime('%H:%M:%S'), 'epoch': round(time.time(), 1),
               'cpu_pct': round(sum(cores) / ncpu, 1), 'core_max_pct': max(cores),
               'cpu_perf_pct': slow['cpu_perf_pct'], 'ac': bat.power_plugged if bat else None,
               'ram_used_gb': round((vm.total - vm.available) / 2**30, 2), 'ram_free_gb': round(vm.available / 2**30, 2),
               'swap_pct': psutil.swap_memory().percent, 'gpu': gpu(), 'nics': nics, 'roles': roles,
               'agent_top_threads_pct': sorted(hot_threads, reverse=True)[:5],
               'agent_latency_ms': agent_latency_ms(), 'video': media_rows(source),
               'others_top': {k: round(v, 2) for k, v in sorted(others.items(), key=lambda x: -x[1])[:4]}}
        out.write(json.dumps(row) + '\n')
        out.flush()
