"""Armazenamento em memória (sem banco/PII) de telemetria amostrada do player (?diagvideo=1).

Usado exclusivamente para diagnóstico/admin (ex.: comparação PC × celular na mesma sessão).
"""
from __future__ import annotations

from collections import OrderedDict, deque
from datetime import datetime, timezone
import json
import logging
import math
import threading

log = logging.getLogger('locaplay.video_diag')

MAX_SESSIONS = 64
MAX_SAMPLES_PER_SESSION = 180

_NUMERIC_SERIES = (
    'scale_factor',
    'bitrate_kbps',
    'frames_per_second',
    'qp_avg',
    'decode_ms',
    'jitter_ms',
    'jitter_buffer_ms',
    'jitter_buffer_delay',
)
_COUNTER_FIELDS = (
    'frames_received',
    'frames_decoded',
    'frames_dropped',
    'key_frames_decoded',
    'pli_count',
    'nack_count',
    'fir_count',
    'packets_lost',
    'freeze_count',
    'total_freezes_duration',
)

_lock = threading.Lock()
_sessions: OrderedDict[str, deque[dict]] = OrderedDict()


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    idx = max(0, min(len(sorted_vals) - 1, math.ceil(len(sorted_vals) * pct) - 1))
    return round(sorted_vals[idx], 3)


def _stats(values: list[float]) -> dict | None:
    if not values:
        return None
    ordered = sorted(values)
    return {
        'count': len(ordered),
        'min': round(ordered[0], 3),
        'p50': _percentile(ordered, 0.5),
        'p90': _percentile(ordered, 0.9),
        'max': round(ordered[-1], 3),
        'avg': round(sum(ordered) / len(ordered), 3),
    }


def _device_group(device_family: str | None) -> str:
    if device_family in ('ios', 'android'):
        return 'celular'
    if device_family == 'desktop':
        return 'pc'
    return 'outro'


def record_sample(session_id: str, *, device_family: str | None, browser_family: str | None,
                  os_family: str | None, metrics: dict) -> dict:
    """Registra uma amostra sanitizada (zero PII) e emite log estruturado."""
    sid = str(session_id)
    now_iso = datetime.now(timezone.utc).isoformat()
    entry = {
        'recorded_at': now_iso,
        'device_family': device_family if device_family in ('desktop', 'ios', 'android') else 'unknown',
        'device_group': _device_group(device_family),
        'browser_family': browser_family or 'Outro',
        'os_family': os_family or 'Outro',
        'metrics': dict(metrics),
    }
    with _lock:
        bucket = _sessions.get(sid)
        if bucket is None:
            while len(_sessions) >= MAX_SESSIONS:
                _sessions.popitem(last=False)
            bucket = deque(maxlen=MAX_SAMPLES_PER_SESSION)
            _sessions[sid] = bucket
        else:
            _sessions.move_to_end(sid)
        bucket.append(entry)
    log.info('player_video_metrics %s', json.dumps({
        'session_id': sid,
        'device_family': entry['device_family'],
        'device_group': entry['device_group'],
        'browser_family': entry['browser_family'],
        'os_family': entry['os_family'],
        **entry['metrics'],
    }, separators=(',', ':')))
    return entry


def _summarize_group(samples: list[dict]) -> dict | None:
    if not samples:
        return None
    series = {}
    for field in _NUMERIC_SERIES:
        vals = [float(s['metrics'][field]) for s in samples
                if isinstance(s['metrics'].get(field), (int, float)) and math.isfinite(s['metrics'][field])]
        series[field] = _stats(vals)

    counters = {}
    for field in _COUNTER_FIELDS:
        vals = [s['metrics'][field] for s in samples
                if isinstance(s['metrics'].get(field), (int, float)) and math.isfinite(s['metrics'][field])]
        counters[field] = max(vals) if vals else None

    qp_totals = [
        s['metrics']['qp_sum'] / s['metrics']['frames_decoded']
        for s in samples
        if (isinstance(s['metrics'].get('qp_sum'), (int, float))
            and isinstance(s['metrics'].get('frames_decoded'), (int, float))
            and s['metrics']['frames_decoded'] > 0)
    ]

    def _distinct(field: str):
        seen = []
        for s in samples:
            val = s['metrics'].get(field)
            if val is not None and val not in seen:
                seen.append(val)
        return seen

    resolutions = []
    displays = []
    for s in samples:
        m = s['metrics']
        if m.get('frame_width') and m.get('frame_height'):
            label = f"{int(m['frame_width'])}x{int(m['frame_height'])}"
            if label not in resolutions:
                resolutions.append(label)
        if m.get('display_width') and m.get('display_height'):
            dpr = m.get('device_pixel_ratio')
            label = f"{int(m['display_width'])}x{int(m['display_height'])}" + (f"@{dpr}x" if dpr else '')
            if label not in displays:
                displays.append(label)

    return {
        'samples': len(samples),
        'device_families': sorted({s['device_family'] for s in samples}),
        'browsers': sorted({s['browser_family'] for s in samples}),
        'operating_systems': sorted({s['os_family'] for s in samples}),
        'resolutions': resolutions,
        'displays': displays,
        'codecs': _distinct('codec'),
        'profile_level_ids': _distinct('profile_level_id'),
        'decoders': _distinct('decoder_implementation'),
        'power_efficient_decoder': _distinct('power_efficient_decoder'),
        'qp_cumulative_avg': round(qp_totals[-1], 2) if qp_totals else None,
        'series': series,
        'counters_max': counters,
        'first_sample_at': samples[0]['recorded_at'],
        'last_sample_at': samples[-1]['recorded_at'],
    }


def session_report(session_id: str) -> dict:
    """Monta o relatório da sessão agrupado por PC × celular."""
    sid = str(session_id)
    with _lock:
        samples = list(_sessions.get(sid, ()))
    by_group: dict[str, list[dict]] = {'pc': [], 'celular': [], 'outro': []}
    for sample in samples:
        by_group.setdefault(sample['device_group'], []).append(sample)
    pc = _summarize_group(by_group['pc'])
    mobile = _summarize_group(by_group['celular'])
    other = _summarize_group(by_group['outro'])
    comparison = None
    if pc and mobile:
        def _delta(field: str):
            a = (pc['series'].get(field) or {}).get('p50')
            b = (mobile['series'].get(field) or {}).get('p50')
            if a is None or b is None:
                return None
            return {'pc_p50': a, 'celular_p50': b, 'diff_pc_minus_celular': round(a - b, 3)}
        comparison = {
            'scale_factor': _delta('scale_factor'),
            'bitrate_kbps': _delta('bitrate_kbps'),
            'frames_per_second': _delta('frames_per_second'),
            'qp_avg': _delta('qp_avg'),
            'decode_ms': _delta('decode_ms'),
            'jitter_ms': _delta('jitter_ms'),
            'jitter_buffer_ms': _delta('jitter_buffer_ms'),
        }
    return {
        'session_id': sid,
        'total_samples': len(samples),
        'pc': pc,
        'celular': mobile,
        **({'outro': other} if other else {}),
        'comparison': comparison,
        'samples': samples,
    }


def clear() -> None:
    """Limpa o buffer em memória (uso exclusivo em testes)."""
    with _lock:
        _sessions.clear()
