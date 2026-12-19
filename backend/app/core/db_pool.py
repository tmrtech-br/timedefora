"""Instrumentação local, sem consulta adicional, SQL, DSN ou identificadores pessoais."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import os
import threading
import time

from psycopg_pool import ConnectionPool, PoolTimeout

from ..config import settings

log = logging.getLogger('locaplay.db_pool')

# Quantas conexões do pool o contexto atual (thread/tarefa) já segura. Pedir outra com a primeira em mãos,
# com o pool pequeno (max_size) e muitas threads, é a receita de espera circular: cada thread segura uma
# conexão e espera outra até o timeout do pool.
held_connections: ContextVar[int] = ContextVar('db_held_connections', default=0)
_nested_warned: set[str] = set()


class ObservedConnectionPool(ConnectionPool):
    """Mantém o contrato do psycopg e limita a telemetria a um registro/30s/pool."""

    def __init__(self, *args, **kwargs):
        self._metrics_lock = threading.Lock()
        self._metrics_last = float('-inf')
        super().__init__(*args, **kwargs)

    def _observe(self, started, timed_out):
        if not settings.db_pool_metrics:
            return
        now = time.monotonic()
        with self._metrics_lock:
            if now - self._metrics_last < 30:
                return
            self._metrics_last = now
        stats = self.get_stats()
        size = stats.get('pool_size', 0)
        available = stats.get('pool_available', 0)
        # pool_size inclui conexões ainda em abertura: ocupadas é uma estimativa.
        log.info('db_pool pid=%s pool=%s size=%s available=%s occupied_or_connecting=%s waiting=%s '
                 'max=%s acquire_ms=%.1f timeout=%s requests_errors=%s',
                 os.getpid(), self.name, size, available, max(0, size - available),
                 stats.get('requests_waiting', 0), self.max_size,
                 (now - started) * 1000, timed_out, stats.get('requests_errors', 0))

    @contextmanager
    def connection(self, timeout=None):
        started = time.monotonic()
        entered = False
        if held_connections.get():
            self._warn_nested()
        try:
            with super().connection(timeout=timeout) as conn:
                entered = True
                self._observe(started, False)
                token = held_connections.set(held_connections.get() + 1)
                try:
                    yield conn
                finally:
                    held_connections.reset(token)
        except PoolTimeout:
            if not entered:
                self._observe(started, True)
            raise

    def _warn_nested(self):
        """Registra (uma vez por local) o checkout aninhado; só o local do código, sem SQL nem dados."""
        from .db import _caller_site
        site = _caller_site()
        if site in _nested_warned or len(_nested_warned) >= 64:
            return
        _nested_warned.add(site)
        log.warning('Conexão pedida com outra já em uso no mesmo fluxo (risco de espera circular no pool %s, '
                    'max_size=%s): %s', self.name, self.max_size, site)
