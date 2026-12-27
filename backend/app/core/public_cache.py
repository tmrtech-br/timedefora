"""Card 537: cache em memória de poucos segundos para as leituras públicas do catálogo.

Só guarda valor IGUAL PARA TODOS. Dado de usuário e fila ao vivo (live_queue, my_position) são consultados a cada
pedido e nunca passam por aqui. Os valores devolvidos são compartilhados entre pedidos: quem chama não pode alterá-los.
"""
import os
import threading
import time
from typing import Any, Callable, Hashable

from starlette.requests import Request
from starlette.responses import Response

_DEFAULT_TTL = 10.0
_MAX_WAIT = 10.0
# Só a CDN da Vercel lê este cabeçalho (ele não chega ao navegador, que continua com no-store).
_CDN_POLICY = 'max-age=5, stale-while-revalidate=10'

_lock = threading.Lock()
# O filtro `owner` vem da query pública: cada balde tem seu teto, e chaves aleatórias só giram o próprio.
_MAX_ENTRIES = {'main': 16, 'owner': 16, 'live': 64, 'detail': 64}
_entries: dict[str, dict[Hashable, tuple[float, Any]]] = {name: {} for name in _MAX_ENTRIES}
_loading: dict[tuple[str, Hashable], threading.Event] = {}


def ttl_seconds() -> float:
    """PUBLIC_CACHE_TTL_SECONDS (padrão 10, máximo 15; 0 desliga sem reverter código)."""
    try:
        value = float(os.getenv('PUBLIC_CACHE_TTL_SECONDS', str(_DEFAULT_TTL)))
    except ValueError:
        return _DEFAULT_TTL
    return value if 0 <= value <= 15 else _DEFAULT_TTL


def clear() -> None:
    with _lock:
        for entries in _entries.values():
            entries.clear()


def cached(key: Hashable, loader: Callable[[], Any], bucket: str = 'main', max_ttl: float = 15) -> Any:
    """Uma única thread recarrega; enquanto isso as demais recebem o valor vencido (até 2x o TTL) ou esperam.
    Se a recarga falhar, quem esperava lê por conta própria, em paralelo (nunca em fila).
    A chave deve incluir a geração do que invalida o valor (parâmetros, catálogo)."""
    ttl = min(ttl_seconds(), max_ttl)
    if ttl <= 0:
        return loader()
    entries = _entries[bucket]
    with _lock:
        hit = entries.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        gate = _loading.get((bucket, key))
        leader = gate is None
        if leader:
            gate = _loading[(bucket, key)] = threading.Event()
    if not leader:
        if hit and time.monotonic() - hit[0] < 2 * ttl:
            return hit[1]
        gate.wait(_MAX_WAIT)  # recarga travada não segura a thread: passado o limite, lê por conta própria
        with _lock:
            new = entries.get(key)
        # Só vale o que foi lido enquanto esperávamos.
        return new[1] if new is not None and new is not hit else _load(entries, bucket, key, loader)
    try:
        return _load(entries, bucket, key, loader)
    finally:
        with _lock:
            _loading.pop((bucket, key), None)
        gate.set()


def _load(entries: dict, bucket: str, key: Hashable, loader: Callable[[], Any]) -> Any:
    started = time.monotonic()
    value = loader()
    with _lock:
        entries.pop(key, None)
        while len(entries) >= _MAX_ENTRIES[bucket]:
            entries.pop(next(iter(entries)))
        entries[key] = (started, value)
    return value


def allow_cdn(request: Request, response: Response, session_cookie: str) -> None:
    """Libera cache curto na CDN só para pedido anônimo. Usar apenas em resposta idêntica para todos: a CDN
    entrega a mesma cópia também a quem está logado."""
    if session_cookie not in request.cookies and 'authorization' not in request.headers:
        response.headers['Vercel-CDN-Cache-Control'] = _CDN_POLICY
