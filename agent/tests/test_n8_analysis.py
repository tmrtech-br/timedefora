"""Regressões da análise offline: faltantes, rotação duplicada, virada de dia."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace as NS

spec = importlib.util.spec_from_file_location('analisa_n8', Path(__file__).parents[2]/'tools'/'analisa_n8.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_analysis_deduplicates_histograms_and_missing_browser(tmp_path):
    row = {'encode_wall_hist_ms_json': json.dumps({'5': 9, '20': 1}),
           'cpu_proc_pct_de_1_nucleo_logico': 80}
    text = '2026-12-16 23:59:59 INFO perf_summary '+json.dumps(row)+'\n'
    text += '2026-12-17 00:00:00 INFO video_metrics '+json.dumps({'fps_enviado':30,'encoder':'passthrough'})+'\n'
    text += '2026-12-16 23:59:58 INFO h264_repasse causa=ativo primeiro_pacote_enviado=true\n'
    text += '2026-12-17 00:00:01 INFO h264_repasse causa=banda_persistente duracao_modo_s=3\n'
    for suffix in ('', '.1'):
        (tmp_path/('agent-tecnico.log'+suffix)).write_text(text, encoding='utf-8')
    args = NS(date='2026-12-16',start='23:59:58',end='00:00:02',label='B',logs=tmp_path,
              glob='agent-tecnico.log*',console=None,resources=None,browser=None)
    result = module.analyze(args)
    assert result['perf_rows'] == 1
    assert result['encode_wall_ms']['p95'] == 20
    assert result['freezes_browser'] is None
    assert result['mode_seconds_from_logs'] == {'unknown':0,'passthrough':3,'nvenc':1}
    assert result['passthrough_time_pct_lower_bound'] == 75


def test_browser_uses_counter_deltas(tmp_path):
    (tmp_path/'agent-tecnico.log').write_text('', encoding='utf-8')
    browser = tmp_path/'browser.csv'
    browser.write_text('time,framesDecoded,freezeCount,jitterBufferDelay,jitterBufferEmittedCount\n'
                       '2026-12-17T10:00:00,100,3,1,100\n'
                       '2026-12-17T10:00:10,400,3,1.6,400\n', encoding='utf-8')
    args = NS(date='2026-12-17',start='10:00:00',end='10:00:10',label='A',logs=tmp_path,
              glob='*.log',console=None,resources=None,browser=browser)
    result = module.analyze(args)
    assert result['fps_decoded_browser']['mean'] == 30
    assert result['freezes_browser'] == 0
    assert result['jitter_buffer_ms_browser']['mean'] == 2
