"""Leitura segura dos registros: cauda de arquivo, nível da linha, máscara de segredos e última medição de vídeo."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

MAX_TAIL_BYTES = 256 * 1024
MAX_LINES = 600

_LEVEL_PATTERNS = (
    (re.compile(r'\[(?:ERROR|CRITICAL|ERRO)\]|^\s*(?:ERROR|CRITICAL):|\bERR\b|Traceback'), 'erro'),
    (re.compile(r'\[(?:WARN(?:ING)?|AVISO)\]|^\s*WARN(?:ING)?:|\bWRN\b'), 'aviso'),
    (re.compile(r'\[DEBUG\]|^\s*DEBUG:'), 'detalhe'),
)

_SECRET_PATTERNS = (
    (re.compile(r'(--token\s+)\S+', re.I), r'\1***'),
    (re.compile(r'eyJ[A-Za-z0-9_\-]{20,}(?:\.[A-Za-z0-9_\-]{10,}){0,2}'), '***'),
    (re.compile(r'(?i)(bearer\s+)[A-Za-z0-9._\-]{16,}'), r'\1***'),
    (re.compile(r'(?i)((?:token|senha|password|secret|authorization|api[_-]?key)["\']?\s*[:=]\s*["\']?)(?:bearer\s+)?[^\s"\',}]+'), r'\1***'),
)

_VIDEO_RE = re.compile(r'^(\d\d):(\d\d):(\d\d) .*?video_metrics (\{.*\})\s*$')


def redact(text: str) -> str:
    """Esconde tokens, senhas e chaves que apareçam por engano numa linha de registro."""
    for pattern, repl in _SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def level_of(line: str) -> str:
    for pattern, level in _LEVEL_PATTERNS:
        if pattern.search(line):
            return level
    return 'info'


def read_tail(path: Path, max_bytes: int = MAX_TAIL_BYTES) -> tuple[str, int]:
    """Últimos `max_bytes` do arquivo (texto) e o tamanho total, sem carregar o arquivo inteiro."""
    try:
        size = path.stat().st_size
        with path.open('rb') as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
            data = f.read()
    except OSError:
        return '', 0
    text = data.decode('utf-8', errors='replace')
    if size > max_bytes:
        text = text.split('\n', 1)[-1]  # descarta a primeira linha, quase sempre cortada
    return text, size


def read_since(path: Path, offset: int, max_bytes: int = MAX_TAIL_BYTES) -> tuple[str, int]:
    """Texto novo desde `offset` (reinicia do começo da cauda se o arquivo foi trocado ou encolheu)."""
    try:
        size = path.stat().st_size
    except OSError:
        return '', 0
    if offset <= 0 or offset > size:
        return read_tail(path, max_bytes)
    if size == offset:
        return '', size
    with path.open('rb') as f:
        f.seek(max(offset, size - max_bytes))
        data = f.read()
    return data.decode('utf-8', errors='replace'), size


def to_entries(text: str, limit: int = MAX_LINES) -> list[dict]:
    entries = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        entries.append({'t': redact(line)[:600], 'n': level_of(line)})
    return entries[-limit:]


def latest(directory: Path, pattern: str, exclude: str = '') -> Path | None:
    try:
        files = [p for p in directory.glob(pattern) if p.is_file() and not (exclude and p.name.endswith(exclude))]
    except OSError:
        return None
    return max(files, key=lambda p: p.stat().st_mtime, default=None)


def last_video_metrics(path: Path | None, now: datetime | None = None) -> dict | None:
    """Última linha `video_metrics` do registro do agente com a idade em segundos (None se não houver)."""
    if path is None:
        return None
    text, _ = read_tail(path, 96 * 1024)
    now = now or datetime.now()
    for line in reversed(text.splitlines()):
        m = _VIDEO_RE.match(line)
        if not m:
            continue
        try:
            data = json.loads(m[4])
        except ValueError:
            continue
        at = now.replace(hour=int(m[1]), minute=int(m[2]), second=int(m[3]), microsecond=0)
        age = (now - at).total_seconds()
        if age < -60:  # virou o dia
            age += 86400
        keep = ('codec', 'encoder', 'preset', 'resolucao', 'fps_enviado', 'fps_recebido', 'bitrate_efetivo_bps', 'bitrate_alvo_bps',
                'encode_media_ms', 'encode_p95_ms', 'rede_perda_max_pct', 'rede_rtt_ms', 'rede_jitter_max_ms', 'banda_estimada_ultima_bps',
                'aparelho', 'rota_ice', 'pedidos_quadro_chave')
        return {'age_s': max(0.0, age), 'dados': {k: data.get(k) for k in keep if k in data}}
    return None
