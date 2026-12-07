"""Prévia da tela de um console para o painel local (MEL-0101): um quadro JPEG reduzido, sob demanda.

Reaproveita o último quadro que o agente já tem; não abre conexão, não codifica vídeo e guarda o resultado por
meio segundo para que vários pedidos do painel não repitam a conversão.
"""
from __future__ import annotations

import io
import threading
import time

MAX_WIDTH = 480
QUALITY = 60
CACHE_SECONDS = 0.5

_lock = threading.Lock()
_cache: dict[str, tuple[float, bytes]] = {}


class PreviewUnavailable(Exception):
    """Ainda não há quadro de vídeo para mostrar."""


def _to_image(frame):
    if frame is None:
        raise PreviewUnavailable('Nenhum quadro de vídeo recebido do console ainda.')
    if hasattr(frame, 'to_image'):          # av.VideoFrame
        return frame.to_image()
    if hasattr(frame, 'convert') and hasattr(frame, 'size'):   # PIL.Image
        return frame
    if hasattr(frame, 'shape') and hasattr(frame, 'dtype') and getattr(frame, 'ndim', 0) == 3:   # numpy RGB (rota chiaki)
        from PIL import Image
        return Image.fromarray(frame)
    raise PreviewUnavailable('Formato de quadro sem suporte para a prévia.')


def jpeg_preview(key: str, get_frame, *, now=time.monotonic) -> bytes:
    """JPEG do quadro atual (largura máx. 480 px). `get_frame` devolve o quadro mais recente ou None."""
    t = now()
    with _lock:
        hit = _cache.get(key)
        if hit and t - hit[0] < CACHE_SECONDS:
            return hit[1]
    image = _to_image(get_frame()).convert('RGB')
    if image.width > MAX_WIDTH:
        image = image.resize((MAX_WIDTH, max(1, round(image.height * MAX_WIDTH / image.width))))
    buf = io.BytesIO()
    image.save(buf, format='JPEG', quality=QUALITY)
    data = buf.getvalue()
    with _lock:
        _cache[key] = (t, data)
        for k in [k for k, (at, _) in _cache.items() if t - at > 60]:
            _cache.pop(k, None)
    return data
