"""Extensão offline de baseline-2026-12-16/analisa_ab.py; só biblioteca padrão.

python analisa_n8.py 15:01:00 15:04:00 A1080 --date 2026-12-16 --logs DIR --glob q4096.log*
Não imprime linhas de log, SDP, IPs ou identidades. null significa não medido.
"""
import argparse
import collections
import csv
import datetime as dt
import json
import math
from pathlib import Path
import re
import statistics


def summary(values):
    v = sorted(x for x in values if isinstance(x, (float, int)) and math.isfinite(x))
    if not v:
        return None
    return dict(n=len(v), mean=round(statistics.mean(v), 3),
                p50=v[math.ceil(len(v)*.5)-1], p95=v[math.ceil(len(v)*.95)-1], max=v[-1])


def decode(value):
    if isinstance(value, dict):
        return value
    try:
        return json.loads(value or '{}')
    except (TypeError, ValueError):
        return {}


def analyze(args):
    start = dt.datetime.fromisoformat(args.date + 'T' + args.start)
    end = dt.datetime.fromisoformat(args.date + 'T' + args.end)
    if end <= start:
        end += dt.timedelta(days=1)
    perf, video, events = [], [], []
    seen = set()
    malformed = 0
    files = sorted(Path(args.logs).glob(args.glob))
    if not files:
        raise ValueError('Nenhum arquivo corresponde ao diretorio/glob informado.')
    for path in files:
        if not path.is_file():
            continue
        with path.open(encoding='utf-8', errors='replace') as stream:
            for line in stream:
                match = re.match(r'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:[,.]\d+)?', line)
                if not match:
                    continue
                stamp = dt.datetime.fromisoformat(match[1])
                is_event = 'h264_repasse ' in line
                if (not (start <= stamp < end or (is_event and stamp < start)) or line in seen):
                    continue
                seen.add(line)
                if 'perf_summary ' in line or 'video_metrics ' in line:
                    try:
                        row = json.loads(line[line.index('{'):])
                    except (ValueError, TypeError):
                        malformed += 1
                        continue
                    identity = row.get('console_id')
                    if args.console and identity and identity != args.console:
                        continue
                    if 'video_metrics ' in line:
                        video.append((stamp, row))
                    else:
                        perf.append((stamp, row))
                if 'h264_repasse ' in line:
                    cause = re.search(r'causa=([a-zA-Z0-9_]+)', line)
                    if cause:
                        events.append(dict(time=stamp.isoformat(), cause=cause[1],
                                           fallback='acao=recodificar' in line or cause[1] in (
                                               'dano','banda_persistente','fallback_definitivo')))
    perf.sort(key=lambda x: x[0]); video.sort(key=lambda x: x[0])
    p = [row for _, row in perf]; v = [row for _, row in video]
    diagnostics = [decode(row.get('video_diagnostics_json')) for row in p]
    source_seconds = {}
    for row in diagnostics:
        for second in row.get('source_per_second') or []:
            source_seconds[second['at_s']] = second
    hist = collections.Counter()
    for row in p:
        hist.update({float(k): n for k, n in decode(row.get('encode_wall_hist_ms_json')).items()})
    def quantile(q):
        total = sum(hist.values()); count = 0
        for limit, n in sorted(hist.items()):
            count += n
            if total and count >= math.ceil(total*q):
                return limit if math.isfinite(limit) else 'overflow'
        return None
    def metric(rows, key):
        return summary([row.get(key) for row in rows])
    # Cada relatório de vídeo cobre ~10 s. Aproximação; não é integral exata de transições.
    modes = collections.Counter(row.get('encoder', 'unknown') for row in v)
    # Log sem identidade: filtro --console não pode separar eventos simultâneos.
    events.sort(key=lambda e:e['time'])
    clock, state = start, 'unknown'
    seconds_by_mode = collections.Counter()
    transitions = 0
    for event in events:
        at = dt.datetime.fromisoformat(event['time'])
        if at >= start:
            seconds_by_mode[state] += (at-clock).total_seconds()
            clock = at
        old_state = state
        if event['cause'] in ('ativo', 'volta_idr'):
            state = 'passthrough'
        elif event['fallback']:
            state = 'nvenc'
        if at >= start and state != old_state:
            transitions += 1
    seconds_by_mode[state] += (end-clock).total_seconds()
    result = dict(label=args.label, start=start.isoformat(), end=end.isoformat(),
                  files=len(files), perf_rows=len(p), video_rows=len(v), malformed=malformed,
                  fps_sent=metric(v,'fps_enviado'),
                  fps_received_agent=metric(v,'fps_recebido'), fps_decoded_browser=None,
                  jitter_reported_max_ms=metric(v,'rede_jitter_max_ms'),
                  loss_window_max_pct=metric(v,'rede_perda_max_pct'),
                  freezes_browser=None, idr_forced_windows=sum(row.get('idrs_forcados',0) or 0 for row in v) if v else None,
                  idr_source_observed_seconds=sum(row.get('key_frames',0) or 0 for row in source_seconds.values()) if source_seconds else None,
                  passthrough_events=events, encoder_samples=dict(modes),
                  passthrough_sample_pct=100*modes['passthrough']/len(v) if v else None,
                  passthrough_time_pct_exact=None,
                  mode_seconds_from_logs=dict(seconds_by_mode),
                  passthrough_time_pct_lower_bound=100*seconds_by_mode['passthrough']/(end-start).total_seconds(),
                  passthrough_time_pct_conservative=max(0,100*(seconds_by_mode['passthrough']-transitions)/(end-start).total_seconds()),
                  source_bitrate_bps=metric(diagnostics,'source_bitrate_bps'),
                  output_bitrate_bps=metric(v,'bitrate_efetivo_bps'),
                  encode_wall_ms=dict(p50=quantile(.5),p95=quantile(.95),samples=sum(hist.values()),
                                      method='histogramas agregados; limites superiores dos buckets'),
                  cpu_agent_one_core_pct=metric(p,'cpu_proc_pct_de_1_nucleo_logico'),
                  rtt_ms=metric(v,'rede_rtt_ms'),
                  source_age_max_ms=metric(v,'origem_idade_max_ms'),
                  end_to_end_latency_ms=None,
                  warnings=['fps_recebido e ingresso no agente, nao framesDecoded no navegador.',
                            'Ausencia de eventos ou encode_wall nao comprova ausencia de fallback ou encode zero.',
                            'Integral dos logs tem precisao de 1 s; exige janela completa desde antes do primeiro pacote, uma sessao, logs completos e N8 logging. Sem isso limite inferior nao valida aceite.',
                            'Uma janela deve conter apenas uma sessao/cenario; nao juntar snapshots alternativos com glob amplo.'])
    if args.resources:
        with open(args.resources, encoding='utf-8-sig') as f:
            rows = [r for r in csv.DictReader(f) if args.start <= r['t'] < args.end]
        result['cpu_agent_machine_pct_external'] = summary([float(r['agent_cpu_pct']) for r in rows])
    if args.browser:
        # CSV de contadores cumulativos getStats, amostras 1 Hz, horario local.
        with open(args.browser, encoding='utf-8-sig') as f:
            rows = [r for r in csv.DictReader(f) if start-dt.timedelta(seconds=2) <=
                    dt.datetime.fromisoformat(r['time']) <= end+dt.timedelta(seconds=2)]
        rows.sort(key=lambda r:r['time'])
        rates, jb, freeze = [], [], 0
        for a, b in zip(rows, rows[1:]):
            seconds = (dt.datetime.fromisoformat(b['time'])-dt.datetime.fromisoformat(a['time'])).total_seconds()
            if seconds <= 0:
                continue
            def delta(key):
                return float(b[key])-float(a[key])
            if delta('framesDecoded') < 0 or delta('freezeCount') < 0:
                raise ValueError('Contador reiniciou: separe por sessao/SSRC.')
            rates.append(delta('framesDecoded')/seconds)
            freeze += delta('freezeCount')
            emitted = delta('jitterBufferEmittedCount')
            if emitted > 0:
                jb.append(1000*delta('jitterBufferDelay')/emitted)
        result['fps_decoded_browser'] = summary(rates)
        result['freezes_browser'] = freeze if len(rows)>1 else None
        result['jitter_buffer_ms_browser'] = summary(jb)
        result['browser_coverage_seconds'] = ((dt.datetime.fromisoformat(rows[-1]['time'])-
            dt.datetime.fromisoformat(rows[0]['time'])).total_seconds()) if rows else 0
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('start', help='HH:MM:SS local; inclusivo')
    parser.add_argument('end', help='HH:MM:SS local; exclusivo nos logs')
    parser.add_argument('label')
    parser.add_argument('--date', default='2026-12-17')
    parser.add_argument('--logs', required=True)
    parser.add_argument('--glob', default='agent-tecnico.log*')
    parser.add_argument('--console')
    parser.add_argument('--resources', help='CSV agente-recursos.ps1 existente')
    parser.add_argument('--browser', help='CSV cumulativo getStats, descrito no roteiro')
    parser.add_argument('--out')
    args = parser.parse_args()
    try:
        output = json.dumps(analyze(args), ensure_ascii=False, indent=2, allow_nan=False)
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(2, 'Entrada invalida: ' + str(exc) + '\n')
    if args.out:
        Path(args.out).write_text(output+'\n', encoding='utf-8')
    else:
        print(output)


if __name__ == '__main__':
    main()
