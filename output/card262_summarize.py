"""Summarize local benchmark artifacts without test identities or SQL text."""
import json
from pathlib import Path
import re
import sys
import hashlib
import importlib.metadata

OUT = Path(__file__).parent / 'card262-data'


def distribution(values):
    values = sorted(values)
    def pct(p):
        x = (len(values) - 1) * p
        i = int(x)
        return round(values[i] + (values[min(i + 1, len(values) - 1)] - values[i]) * (x - i), 3)
    return {'n': len(values), 'p95': pct(.95), 'p99': pct(.99), 'max': round(values[-1], 3)} if values else {}


for label in sys.argv[1:]:
    report = json.loads((OUT / f'{label}_report.json').read_text())
    samples = [json.loads(line) for line in (OUT / f'{label}-pool.jsonl').read_text().splitlines()]
    log = (OUT / f'{label}-probe.log').read_text()
    result = {'label': label, 'stages': [{k: s[k] for k in ('stage', 'overall', 'db_metrics', 'sys_metrics')}
                                       for s in report['stages']], 'profile_includes_warmup': True}
    for metric in ['wait_ms', 'tx_enter_ms', 'connection_enter_ms', 'query_ms', 'thread_queue_ms', 'service_ms']:
        result[metric] = distribution([float(v) for v in re.findall(r'\b' + metric + r'=([\d.]+)', log)])
    result['pool'] = {k: samples[-1].get(k, 0) - samples[0].get(k, 0)
                      for k in ('requests_num', 'requests_queued', 'requests_wait_ms', 'requests_errors')}
    result['peaks'] = {k: max(s.get(k, 0) for s in samples)
                       for k in ('requests_waiting', 'pool_size', 'threads_borrowed', 'threads_waiting')}
    (OUT / f'{label}-summary.json').write_text(json.dumps(result, indent=2))
    print(json.dumps({k: v for k, v in result.items() if k != 'stages'}, indent=2))

labels = ['base3', 'candidate1', 'base4', 'candidate2']
if all((OUT / f'{label}-summary.json').exists() for label in labels):
    evidence = {
        'source_main_sha256': hashlib.sha256((OUT.parents[1] / 'backend/app/main.py').read_bytes()).hexdigest(),
        'python': sys.version.split()[0],
        'packages': {p: importlib.metadata.version(p) for p in
                     ['fastapi', 'starlette', 'psycopg', 'psycopg-pool', 'httpx', 'anyio', 'psutil', 'uvicorn']},
        'configuration': {'vus': 100, 'duration_s': 40, 'warmup_vus': 5, 'warmup_s': 10,
                          'think_ms': 300, 'max_rps': 200, 'random_seed': 262,
                          'pool_max': 10, 'api_workers': 1, 'postgres': '18.4',
                          'shared_ssl_context': True, 'synthetic_heartbeat_load': False},
        'runs': {},
    }
    for label in labels:
        entry = json.loads((OUT / f'{label}-summary.json').read_text())
        entry['full_stages'] = json.loads((OUT / f'{label}_report.json').read_text())['stages']
        sql = OUT / f'{label}-sql.json'
        entry['sql_log'] = json.loads(sql.read_text()) if sql.exists() else None
        evidence['runs'][label] = entry
    (OUT.parent / 'card262-evidencias.json').write_text(json.dumps(evidence, indent=2), encoding='utf8')
