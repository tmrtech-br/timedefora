"""Opt-in, bounded database accounting. Never retain SQL, parameters or row values.

libpq exposes results, not socket byte/round-trip counters. Payload estimates below
exclude protocol metadata, TLS, COPY and traffic outside our synchronous pools.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from datetime import datetime, timezone
import json
import logging
import os
import sys
import threading
import time

import psycopg

from ..config import settings

log = logging.getLogger('locaplay.db_egress')
MAX_BUCKETS = 256
MAX_SCOPE_SITES = 64
SAMPLE_ROWS = 4
SAMPLE_COLUMNS = 8
WINDOW_SECONDS = 60
_current = ContextVar('db_egress_scope', default=None)
_lock = threading.Lock()
_buckets = {}
_window_started = time.monotonic()
_window_id = 0
_failure_logged = False
_failure_lock = threading.Lock()


def enabled():
    return settings.db_egress_metrics


@dataclass
class Counters:
    calls: int = 0
    rows_received: int = 0
    rows_affected: int = 0
    result_sets: int = 0
    sampled_cells: int = 0
    returned_cells: int = 0
    payload_bytes_sampled: int = 0
    payload_bytes_estimate: int = 0
    result_protocol_bytes_estimate: int = 0
    command_cycles: int = 0
    transactions_started: int = 0
    transaction_commands: int = 0
    errors: int = 0
    measurement_errors: int = 0
    scopes: int = 0

    def add(self, other):
        for name in self.__dataclass_fields__:
            setattr(self, name, getattr(self, name) + getattr(other, name))


@dataclass
class Scope:
    operation: str
    sites: dict = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)
    closed: bool = False

    def add(self, site, counters):
        with self.lock:
            if self.closed:
                _publish('background.unscoped', {site: counters})
                return
            if site not in self.sites and len(self.sites) >= MAX_SCOPE_SITES:
                site = '<overflow>'
            self.sites.setdefault(site, Counters()).add(counters)


def _site():
    # Code locations only: never SQL fingerprints (literals can leak through them).
    frame = sys._getframe(1)
    try:
        for _ in range(16):
            if frame is None:
                break
            module = frame.f_globals.get('__name__', '')
            if module.startswith('app.') and module not in (__name__, 'app.core.db'):
                return f'{module}:{frame.f_code.co_name}:{frame.f_lineno}'
            frame = frame.f_back
        return '<driver>'
    finally:
        del frame


def _record(counters, site=None):
    try:
        current = _current.get()
        if current is not None:
            current.add(site or _site(), counters)
        else:
            _publish('background.unscoped', {site or _site(): counters})
    except Exception:
        # Observability must not change the result or expose the original error.
        pass


def _result_counts(results):
    counts = Counters()
    for result in results:
        rows, columns = result.ntuples, result.nfields
        counts.result_sets += 1
        counts.rows_received += rows
        if not columns:
            counts.rows_affected += max(0, result.command_tuples or 0)
        cells = rows * columns
        counts.returned_cells += cells
        # PostgreSQL v3 RowDescription/DataRow/CommandComplete framing, not TCP/TLS.
        # Attribute names are measured and immediately discarded, never retained.
        framing = (7 + sum(19 + len(result.fname(col) or b'') for col in range(columns))) if columns else 0
        framing += rows * (7 + 4 * columns)
        framing += 6 + len(result.command_status or b'')
        counts.result_protocol_bytes_estimate += framing
        if not cells:
            continue
        sample_rows, sample_columns = min(rows, SAMPLE_ROWS), min(columns, SAMPLE_COLUMNS)
        sample_bytes = 0
        row_indexes = [i * (rows - 1) // max(1, sample_rows - 1) for i in range(sample_rows)]
        column_indexes = [i * (columns - 1) // max(1, sample_columns - 1) for i in range(sample_columns)]
        for row in row_indexes:
            for column in column_indexes:
                # The temporary bytes are discarded immediately; no decoding, repr,
                # hashes, parameter access, row-factory access or value logging.
                value = result.get_value(row, column)
                sample_bytes += len(value) if value is not None else 0
        sampled = sample_rows * sample_columns
        counts.sampled_cells += sampled
        counts.payload_bytes_sampled += sample_bytes
        counts.payload_bytes_estimate += round(sample_bytes * cells / sampled)
        counts.result_protocol_bytes_estimate += round(sample_bytes * cells / sampled)
    return counts


def _observe_results(results, *, calls=1, cycles=1, error=False, site=None, affected=None):
    counters = Counters(calls=calls, command_cycles=cycles, errors=int(error))
    try:
        counters.add(_result_counts(results))
        if affected is not None:
            counters.rows_affected = max(0, affected)
    except Exception:
        counters.measurement_errors += 1
    _record(counters, site)


def _measurement_failure_once():
    global _failure_logged
    try:
        with _failure_lock:
            if _failure_logged:
                return
            _failure_logged = True
        log.warning('db_egress measurement unavailable; some counters omitted')
    except Exception:
        pass


def _safe_site():
    try:
        return _site()
    except Exception:
        _measurement_failure_once()
        return '<measurement>'


def _safe_cursor_observation(cursor, *, site, calls=1, cycles=1, error=False, batch=False, returning=False):
    try:
        _observe_results(() if error else cursor._results, calls=calls, cycles=cycles, error=error, site=site,
                         affected=cursor.rowcount if batch and not returning and not error else None)
    except Exception:
        _measurement_failure_once()
        try:
            _record(Counters(calls=calls, command_cycles=1, errors=int(error), measurement_errors=1),
                    '<measurement>')
        except Exception:
            pass


class EgressCursor(psycopg.Cursor):
    def execute(self, query, params=None, *, prepare=None, binary=None):
        if not enabled():
            return super().execute(query, params, prepare=prepare, binary=binary)
        site = _safe_site()
        try:
            result = super().execute(query, params, prepare=prepare, binary=binary)
        except Exception:
            _safe_cursor_observation(self, error=True, site=site)
            raise
        pending = getattr(getattr(self, '_conn', None), '_egress_pending', None)
        if pending is not None:
            pending.append((self, site))   # em pipeline o resultado ainda não chegou
            return result
        # _results includes all already-received sets, including unfetched rows.
        _safe_cursor_observation(self, site=site)
        return result

    def executemany(self, query, params_seq, *, returning=False):
        if not enabled():
            return super().executemany(query, params_seq, returning=returning)
        site = _safe_site()
        submitted = 0

        def parameters():
            nonlocal submitted
            for params in params_seq:
                submitted += 1
                yield params

        try:
            result = super().executemany(query, parameters(), returning=returning)
        except Exception:
            _safe_cursor_observation(self, calls=submitted, error=True, site=site, batch=True)
            raise
        _safe_cursor_observation(self, calls=submitted, site=site, batch=True, returning=returning)
        return result


class EgressConnection(psycopg.Connection):
    _egress_pending = None

    @contextmanager
    def pipeline(self):
        """Conta as consultas do pipeline quando os resultados chegam (saída do bloco): uma ida só."""
        outer = enabled() and self._egress_pending is None
        if outer:
            self._egress_pending = []
        try:
            with super().pipeline() as pipe:
                yield pipe
        finally:
            if outer:
                pending, self._egress_pending = self._egress_pending, None
                for position, (cursor, site) in enumerate(pending):
                    _safe_cursor_observation(cursor, site=site, cycles=int(position == 0),
                                             error=not getattr(cursor, '_results', None))

    def _exec_command(self, command, result_format=psycopg.pq.Format.TEXT):
        # Psycopg's transaction manager bypasses Cursor for BEGIN/COMMIT/SAVEPOINT.
        # Keep its generator semantics and observe after the original command.
        if not enabled():
            return (yield from super()._exec_command(command, result_format))
        failed = False
        result = None
        # Em pipeline o comando só entra na fila e viaja com a consulta seguinte: sem ida própria (Card 485).
        queued = getattr(self, '_pipeline', None) is not None
        try:
            result = yield from super()._exec_command(command, result_format)
            return result
        except Exception:
            failed = True
            raise
        finally:
            try:
                parts = command.split(None, 1) if isinstance(command, (str, bytes)) else []
                verb = parts[0].upper() if parts else b''
                if isinstance(verb, str):
                    verb = verb.encode('ascii', errors='ignore')
                counters = Counters(command_cycles=int(not queued), errors=int(failed),
                                    transactions_started=int(verb == b'BEGIN'),
                                    transaction_commands=int(verb in (
                                        b'BEGIN', b'COMMIT', b'ROLLBACK', b'SAVEPOINT', b'RELEASE')))
                if result is not None:
                    try:
                        counters.add(_result_counts([result]))
                    except Exception:
                        counters.measurement_errors += 1
                _record(counters, '<transaction>')
            except Exception:
                pass


def _publish(operation, sites, *, force=False):
    global _window_started, _window_id
    now = time.monotonic()
    emitted = []
    with _lock:
        for site, counters in sites.items():
            key = (operation, site)
            if key not in _buckets and len(_buckets) >= MAX_BUCKETS:
                key = ('<overflow>', '<overflow>')
            _buckets.setdefault(key, Counters()).add(counters)
        if force or now - _window_started >= WINDOW_SECONDS:
            elapsed = now - _window_started
            _window_id += 1
            for (op, site), counts in _buckets.items():
                emitted.append(dict(schema=1, process=os.getpid(), window=_window_id,
                                    emitted_at=datetime.now(timezone.utc).isoformat(),
                                    window_seconds=round(elapsed, 3),
                                    operation=op, query_site=site, **vars(counts)))
            _buckets.clear()
            _window_started = now
    for record in emitted:
        try:
            log.info('db_egress %s', json.dumps(record, separators=(',', ':')))
        except Exception:
            pass


@contextmanager
def operation(name):
    if not enabled():
        yield None
        return
    scope = Scope(name)
    token = _current.set(scope)
    try:
        yield scope
    finally:
        _current.reset(token)
        try:
            with scope.lock:
                # One scope marker, never duplicated per query site.
                scope.sites.setdefault('<scope>', Counters()).scopes += 1
                scope.closed = True
                _publish(scope.operation, scope.sites)
        except Exception:
            pass


def observed(name):
    def decorate(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            with operation(name):
                return fn(*args, **kwargs)
        return wrapped
    return decorate


def flush():
    """Best-effort final partial window; no database access."""
    if enabled():
        try:
            _publish('', {}, force=True)
        except Exception:
            pass


class EgressMiddleware:
    """ASGI scope survives sync endpoints/threadpool; label only after routing."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or not enabled():
            return await self.app(scope, receive, send)
        with operation('http.<unmatched>') as current:
            try:
                await self.app(scope, receive, send)
            finally:
                route = scope.get('route')
                template = getattr(route, 'path', None)
                method = scope.get('method', '')
                if template and method in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'):
                    current.operation = f'http.{method} {template}'
