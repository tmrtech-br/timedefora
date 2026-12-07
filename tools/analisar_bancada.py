"""Resume os CSVs da bancada (MEL-0029) contra os criterios candidatos.

Uso:
  python tools/analisar_bancada.py --host bancada/A.csv [--host outro.csv ...] \
      --perf agent/diagnostics/perf-*.csv [--inicio 120] [--fim 0]

--host : CSV do tools/bancada_pc.ps1 (CPU/RAM da maquina e do agente).
--perf : CSVs perf-<sessao>-<parte>.csv do agente (uma ou mais sessoes).
--inicio/--fim : segundos a descartar no comeco/fim de cada arquivo (aquecimento).
Aceita virgula decimal e BOM. So leitura; nao grava nada.
"""
from __future__ import annotations

import argparse
import csv
import glob
import io
import json
import statistics
import sys

csv.field_size_limit(10 ** 9)

CRITERIOS = {
    'cpu_medio_max': 75.0,
    'cpu_p95_max': 90.0,
    'controle_interno_p95_ms_max': 10.0,
    'overhead_pp_max': 2.0,
}


def num(valor):
    if valor is None:
        return None
    texto = str(valor).strip().replace(',', '.')
    if not texto or texto.lower() in ('indisponivel', 'nan', 'none'):
        return None
    try:
        return float(texto)
    except ValueError:
        return None


# Atencao: p50/p95/p99 dos CSVs do agente vem de baldes fixos (0,1/0,5/1/2/5/10/20/50/100/250/500/1000 ms) e valem o
# limite superior do balde. Um p95 de 20 ms significa 'entre 10 e 20 ms'; so compare com o criterio nesse sentido.
def ler(caminho):
    with open(caminho, encoding='utf-8-sig', newline='') as arq:
        bruto = arq.read()
    primeira = bruto.split('\n', 1)[0]
    delim = ';' if primeira.count(';') > primeira.count(',') else ','
    return list(csv.DictReader(io.StringIO(bruto), delimiter=delim))


def pct(valores, p):
    if not valores:
        return None
    ordenado = sorted(valores)
    return ordenado[min(len(ordenado) - 1, max(0, int(round(p * len(ordenado) + 0.5)) - 1))]


def serie(linhas, coluna):
    return [v for v in (num(l.get(coluna)) for l in linhas) if v is not None]


def resumo(valores):
    if not valores:
        return 'sem dados'
    return (f'n={len(valores)} media={statistics.mean(valores):.2f} '
            f'p95={pct(valores, .95):.2f} max={max(valores):.2f}')


def cortar(linhas, coluna_tempo, inicio, fim):
    tempos = [num(l.get(coluna_tempo)) for l in linhas]
    validos = [t for t in tempos if t is not None]
    if not validos or (not inicio and not fim):
        return linhas
    lo, hi = min(validos) + inicio, max(validos) - fim
    return [l for l, t in zip(linhas, tempos) if t is not None and lo <= t <= hi]


def analisar_host(caminho, inicio, fim):
    linhas = cortar(ler(caminho), 'ts_elapsed_s', inicio, fim)
    cpu = serie(linhas, 'cpu_total_pct_da_maquina')
    print(f'\n== HOST {caminho} (cenario {linhas[0].get("cenario") if linhas else "?"}) ==')
    print('CPU maquina %      :', resumo(cpu))
    print('CPU agente %maq    :', resumo(serie(linhas, 'agente_cpu_pct_da_maquina')))
    ram = [v / 1048576 for v in serie(linhas, 'agente_ram_bytes')]
    print('RAM agente MiB     :', resumo(ram))
    livre = [v / 1048576 for v in serie(linhas, 'memoria_disponivel_bytes')]
    print('Mem disponivel MiB :', resumo(livre))
    print('Rede rx KiB/s      :', resumo([v / 1024 for v in serie(linhas, 'rede_rx_bytes_s')]))
    print('Rede tx KiB/s      :', resumo([v / 1024 for v in serie(linhas, 'rede_tx_bytes_s')]))
    print('GPU                :', sorted({l.get('gpu_pct_vram_usada_mib_vram_total_mib_encoder_pct', '') for l in linhas})[:2])
    veredito = []
    if cpu:
        media, p95 = statistics.mean(cpu), pct(cpu, .95)
        veredito.append(('CPU media <= %.0f%%' % CRITERIOS['cpu_medio_max'], media <= CRITERIOS['cpu_medio_max'], f'{media:.1f}'))
        veredito.append(('CPU p95 <= %.0f%%' % CRITERIOS['cpu_p95_max'], p95 <= CRITERIOS['cpu_p95_max'], f'{p95:.1f}'))
    return veredito, (statistics.mean(cpu) if cpu else None)


def analisar_perf(caminhos, inicio, fim):
    veredito = []
    for caminho in caminhos:
        linhas = cortar(ler(caminho), 'ts_monotonic_s', inicio, fim)
        if not linhas:
            print(f'\n== PERF {caminho}: vazio apos corte ==')
            continue
        print(f'\n== PERF {caminho} plataforma={linhas[0].get("plataforma")} janelas={len(linhas)} ==')
        print('CPU proc %maq      :', resumo(serie(linhas, 'cpu_proc_pct_da_maquina')))
        print('CPU proc %1 nucleo :', resumo(serie(linhas, 'cpu_proc_pct_de_1_nucleo_logico')))
        print('CPU maquina %      :', resumo(serie(linhas, 'cpu_maquina_pct')))
        print('threads            :', resumo(serie(linhas, 'threads_n')))
        for etapa in ('loop_lag', 'executor_wait', 'decrypt', 'fec', 'encode_wall',
                      'encode_thread_cpu', 'control_internal', 'control_interval'):
            p95 = serie(linhas, f'{etapa}_p95_ms')
            p99 = serie(linhas, f'{etapa}_p99_ms')
            mx = serie(linhas, f'{etapa}_max_ms')
            if p95:
                print(f'{etapa:18s} p95(max das janelas)={max(p95):.2f}ms p99={max(p99) if p99 else float("nan"):.2f}ms max={max(mx) if mx else float("nan"):.2f}ms')
        stalls = sum(serie(linhas, 'loop_stalls_gt50ms_n'))
        print('stalls laco >50ms  :', int(stalls))
        print('fila receptor max  :', max(serie(linhas, 'receiver_queue_max_n') or [0]),
              ' estouros:', int(sum(serie(linhas, 'receiver_overflow_n'))))
        print('FEC tent/recup/falha:', int(sum(serie(linhas, 'fec_attempts_n'))),
              int(sum(serie(linhas, 'fec_recovered_n'))), int(sum(serie(linhas, 'fec_failed_n'))))
        print('descartados/erros  :', int(sum(serie(linhas, 'descartados_n'))),
              int(sum(serie(linhas, 'erros_coletor_n'))), int(sum(serie(linhas, 'erros_escritor_n'))))
        print('bitrate video kbps :', resumo([v / 1000 for v in serie(linhas, 'video_bitrate_bps')]))
        fps = []
        for linha in linhas:
            try:
                dados = json.loads(linha.get('video_diagnostics_json') or '{}')
            except ValueError:
                continue
            janela = num(linha.get('janela_s'))
            if isinstance(dados.get('frames_new'), (int, float)) and janela:
                fps.append(dados['frames_new'] / janela)     # quadros novos entregues por segundo na janela de 10 s
        if fps:
            ok = sum(1 for v in fps if v >= 28) / len(fps) * 100
            print(f'FPS >=28 em {ok:.1f}% das janelas (n={len(fps)})')
            veredito.append(('FPS>=28 em 95% das janelas', ok >= 95, f'{ok:.1f}%'))
        else:
            print('FPS: frames_new ausente em video_diagnostics_json (ligar video_diagnostics_enabled)')
        ci = serie(linhas, 'control_internal_p95_ms')
        if ci:
            med = statistics.median(ci)   # p95 tipico das janelas; o pior caso aparece na linha control_internal acima
            veredito.append(('controle interno p95 <= 10 ms (mediana das janelas)', med <= CRITERIOS['controle_interno_p95_ms_max'], f'{med:.2f} ms (pior janela {max(ci):.2f} ms)'))
    return veredito


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--host', action='append', default=[])
    ap.add_argument('--perf', nargs='*', default=[])
    ap.add_argument('--inicio', type=float, default=0.0)
    ap.add_argument('--fim', type=float, default=0.0)
    args = ap.parse_args(argv)
    perf = [c for padrao in args.perf for c in sorted(glob.glob(padrao)) or [padrao]]
    if not args.host and not perf:
        ap.error('informe --host e/ou --perf')
    veredito = []
    for caminho in args.host:
        v, _ = analisar_host(caminho, args.inicio, args.fim)
        veredito += v
    if perf:
        veredito += analisar_perf(perf, args.inicio, args.fim)
    print('\n== CRITERIOS CANDIDATOS ==')
    for nome, ok, valor in veredito:
        print(f'[{"OK" if ok else "FALHA"}] {nome}: {valor}')
    print('(overhead da medicao <= +2 pp: comparar A/B ligado x desligado manualmente)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
