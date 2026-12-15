"""Summarize local db_egress logs offline; never connect to a database or Usage API."""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path

COUNTERS = ('calls', 'rows_received', 'rows_affected', 'result_sets', 'sampled_cells',
            'returned_cells', 'payload_bytes_sampled', 'payload_bytes_estimate',
            'result_protocol_bytes_estimate', 'command_cycles', 'transactions_started', 'transaction_commands',
            'errors', 'measurement_errors', 'scopes')


def summarize(paths):
    operations = defaultdict(lambda: {name: 0 for name in COUNTERS})
    sites = defaultdict(lambda: {name: 0 for name in COUNTERS})
    seen = set()
    windows = set()
    discarded = 0
    for path in paths:
        with Path(path).open(encoding='utf-8') as stream:
            for line in stream:
                if 'db_egress {' not in line:
                    continue
                try:
                    record = json.loads(line.split('db_egress ', 1)[1])
                    if record['schema'] != 1:
                        raise ValueError('schema')
                    operation, site = record['operation'], record['query_site']
                    if not isinstance(operation, str) or not isinstance(site, str):
                        raise ValueError('labels')
                    if len(operation) > 256 or len(site) > 256:
                        raise ValueError('labels')
                    values = {name: record[name] for name in COUNTERS}
                    if any(type(value) is not int or value < 0 for value in values.values()):
                        raise ValueError('counter')
                    key = (record['process'], record['emitted_at'], record['window'], operation, site)
                    hash(key)
                    if key in seen:
                        continue
                    seen.add(key)
                    windows.add(key[:3])
                    for name, value in values.items():
                        operations[operation][name] += value
                        sites[(operation, site)][name] += value
                except (KeyError, TypeError, ValueError):
                    discarded += 1
    totals = {name: sum(counts[name] for counts in operations.values()) for name in COUNTERS}
    per_operation = []
    for operation, counters in sorted(operations.items()):
        scopes = counters['scopes']
        per_operation.append(dict(operation=operation, **counters,
                                  calls_per_scope=counters['calls'] / scopes if scopes else None,
                                  command_cycles_per_scope=counters['command_cycles'] / scopes if scopes else None,
                                  round_trips_estimate_per_scope=counters['command_cycles'] / scopes if scopes else None,
                                  transactions_per_scope=counters['transactions_started'] / scopes if scopes else None))
    return dict(totals=totals, operations=per_operation,
                top_sites=[dict(operation=op, query_site=site, **counters)
                           for (op, site), counters in sorted(
                               sites.items(), key=lambda item: item[1]['payload_bytes_estimate'], reverse=True)[:30]],
                top_sites_by_calls=[dict(operation=op, query_site=site, **counters)
                                    for (op, site), counters in sorted(
                                        sites.items(), key=lambda item: item[1]['calls'], reverse=True)[:30]],
                emitted_windows=len(windows), discarded_records=discarded,
                round_trips_estimate=totals['command_cycles'],
                wire_bytes_received=None, physical_round_trips=None)


def reconcile(summary, start_gb, end_gb, days):
    if not all(math.isfinite(v) for v in (start_gb, end_gb, days)) or days <= 0 or end_gb < start_gb or start_gb < 0:
        raise ValueError('Intervalo inválido: não misture ciclos/reset nem reduza o acumulado.')
    usage_bytes = (end_gb - start_gb) * 1_000_000_000
    estimate = summary['totals']['result_protocol_bytes_estimate'] + 6 * summary['totals']['command_cycles']
    return dict(usage_delta_bytes=round(usage_bytes),
                estimated_payload_bytes=summary['totals']['payload_bytes_estimate'],
                estimated_result_and_ready_bytes=estimate,
                unexplained_delta_bytes=round(usage_bytes - estimate),
                daily_usage_gb=(end_gb - start_gb) / days,
                projected_30_day_gb=(end_gb - start_gb) * 30 / days,
                warning='Resíduo inclui metadados/protocolo, erro amostral, lacunas de logs, outros clientes e serviços; não é medição por consulta.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('logs', nargs='+', type=Path)
    parser.add_argument('--before', nargs='+', type=Path, help='Logs do cenário equivalente anterior, para comparar calls/scope')
    parser.add_argument('--usage-start-gb', type=float)
    parser.add_argument('--usage-end-gb', type=float)
    parser.add_argument('--days', type=float)
    args = parser.parse_args()
    report = dict(after=summarize(args.logs),
                  limitations='Payload amostrado não é egress faturado; command_cycles não é round-trip físico; intervalo de Usage deve coincidir com logs de todos os processos.')
    if args.before:
        report['before'] = summarize(args.before)
    usage = (args.usage_start_gb, args.usage_end_gb, args.days)
    if any(value is not None for value in usage):
        if any(value is None for value in usage):
            parser.error('Informe juntos --usage-start-gb, --usage-end-gb e --days.')
        try:
            report['reconciliation'] = reconcile(report['after'], *usage)
        except ValueError as exc:
            parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
