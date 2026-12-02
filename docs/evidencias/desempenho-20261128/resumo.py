"""Resumo do JSONL do monitor. Uso: python resumo.py arquivo.jsonl [HH:MM:SS inicio] [HH:MM:SS fim]"""
import json
import sys
from statistics import mean

rows = [json.loads(x) for x in open(sys.argv[1], encoding='utf-8') if x.strip()]
if len(sys.argv) > 2:
    rows = [r for r in rows if r['ts'] >= sys.argv[2]]
if len(sys.argv) > 3:
    rows = [r for r in rows if r['ts'] <= sys.argv[3]]
if not rows:
    sys.exit('sem amostras')


def stat(name, vals):
    v = sorted(x for x in vals if x is not None)
    if v:
        print(f'{name:28} méd {mean(v):8.2f}  p95 {v[int(0.95 * (len(v) - 1))]:8.2f}  máx {v[-1]:8.2f}')


print(f"{len(rows)} amostras {rows[0]['ts']} -> {rows[-1]['ts']}")
for k in ('cpu_pct', 'core_max_pct', 'cpu_perf_pct', 'ram_used_gb', 'ram_free_gb', 'swap_pct', 'agent_latency_ms'):
    stat(k, [r[k] for r in rows])
print('na tomada:', sorted({str(r['ac']) for r in rows}))
for k in ('gpu', 'enc', 'dec', 'mem_mb', 'temp_c', 'watts'):
    stat('gpu_' + k, [(r['gpu'] or {}).get(k) for r in rows])
for role in sorted({k for r in rows for k in r['roles']}):
    stat(role + ' núcleos', [r['roles'].get(role, {}).get('cpu_cores', 0) for r in rows])
    stat(role + ' RAM MB', [r['roles'].get(role, {}).get('rss_mb', 0) for r in rows])
for i in range(3):
    stat(f'agente thread #{i + 1} %', [r['agent_top_threads_pct'][i] for r in rows if len(r['agent_top_threads_pct']) > i])
for n in sorted({n for r in rows for n in r['nics']}):
    for k in ('rx_mbps', 'tx_mbps', 'drop', 'err'):
        stat(f'{n} {k}', [r['nics'].get(n, {}).get(k, 0) for r in rows])
o = {}
for r in rows:
    for k, v in r['others_top'].items():
        o[k] = o.get(k, 0) + v / len(rows)
print('outros (núcleos médios):', {k: round(v, 2) for k, v in sorted(o.items(), key=lambda x: -x[1])[:6]})
