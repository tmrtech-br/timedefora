"""Acesso ao PostgreSQL/Supabase com pool e transações que registram o ator na auditoria."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import threading
import time
from typing import Any, Callable, Iterator
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from .db_pool import ObservedConnectionPool as ConnectionPool
from psycopg.types.json import Json, Jsonb

from ..config import settings
from .context import actor_id_var, actor_ip_var, request_id_var
from .text_validation import invalid_text_error, validate_text
from .db_egress import EgressConnection, EgressCursor

log = logging.getLogger(__name__)
_POOL_WAIT_WARN_MS = 100.0

_pool: ConnectionPool | None = None
_heartbeat_pool: ConnectionPool | None = None
_pool_lock = threading.RLock()
_commit_actions: ContextVar[tuple[psycopg.Connection, list[Callable[[], None]]] | None] = ContextVar(
    'commit_actions', default=None,
)


def get_pool() -> ConnectionPool:
    with _pool_lock:
        return _get_pool()


def _get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        # prepare_threshold=None: compatível com o pooler do Supabase (modo transação).
        max_size = max(2, int(settings.db_pool_max_size))
        _pool = ConnectionPool(settings.database_url, min_size=1, max_size=max_size, open=True,
                               name='principal',
                               timeout=settings.db_pool_timeout,
                               connection_class=EgressConnection,
                               kwargs={'row_factory': dict_row, 'autocommit': True, 'prepare_threshold': None,
                                       'cursor_factory': EgressCursor})
        import atexit
        atexit.register(close_pool)
    return _pool


def get_heartbeat_pool() -> ConnectionPool:
    """Reserva independente: leituras do site não consomem as vagas de telemetria."""
    global _heartbeat_pool
    with _pool_lock:
        if _heartbeat_pool is None:
            _heartbeat_pool = ConnectionPool(
                settings.database_url, min_size=1, max_size=settings.db_heartbeat_pool_max_size,
                name='heartbeat',
                timeout=settings.db_heartbeat_pool_timeout,
                connection_class=EgressConnection,
                open=True, kwargs={'row_factory': dict_row, 'autocommit': True, 'prepare_threshold': None,
                                   'cursor_factory': EgressCursor},
            )
            import atexit
            atexit.register(close_pool)
        return _heartbeat_pool


def close_pool() -> None:
    global _pool, _heartbeat_pool
    with _pool_lock:
        for pool in (_pool, _heartbeat_pool):
            if pool is not None:
                pool.close()
        _pool = _heartbeat_pool = None


@contextmanager
def tx(actor_id: str | UUID | None = None, *, heartbeat: bool = False,
       exclusive_lifecycle: bool = False) -> Iterator[psycopg.Connection]:
    """Abre transação; define app.actor_id/app.actor_ip/app.request_id para os triggers de auditoria."""
    actions: list[Callable[[], None]] = []
    pool = get_heartbeat_pool() if heartbeat else get_pool()
    wait_start = time.monotonic()
    entered = False
    try:
        with pool.connection() as conn:
            entered = True
            wait_ms = (time.monotonic() - wait_start) * 1000
            if wait_ms >= _POOL_WAIT_WARN_MS:
                log.warning('Espera no pool de conexões: %.1f ms (max_size=%s)', wait_ms, pool.max_size)
            with conn.transaction():
                # Antes de qualquer lock de usuário/console/sessão. Operações normais
                # compartilham a barreira; só a transação curta de exclusão é exclusiva.
                lock = 'pg_advisory_xact_lock' if exclusive_lifecycle else 'pg_advisory_xact_lock_shared'
                # Mesma consulta do set_config: a barreira não acrescenta ida ao banco por transação.
                conn.execute(
                    f"select {lock}(1052026), set_config('app.actor_id', %s, true), set_config('app.actor_ip', %s, true), "
                    "set_config('app.request_id', %s, true)",
                    (str(actor_id or actor_id_var.get() or ''), actor_ip_var.get() or '', request_id_var.get() or ''))
                token = _commit_actions.set((conn, actions))
                try:
                    yield conn
                finally:
                    _commit_actions.reset(token)
    except (UnicodeEncodeError, psycopg.DataError) as exc:
        if isinstance(exc, psycopg.DataError) and not is_invalid_text_db_error(exc):
            raise
        # conn.transaction() já fez rollback; não expor nem registrar o texto da exceção.
        log.warning('Falha de codificação: type=%s', type(exc).__name__)
        raise invalid_text_error() from None
    except Exception:
        if not entered:
            wait_ms = (time.monotonic() - wait_start) * 1000
            log.warning('Falha ao obter conexão do pool após %.1f ms (max_size=%s)', wait_ms, pool.max_size)
        raise
    for action in actions:
        action()


def after_commit(conn: psycopg.Connection, action: Callable[[], None]) -> None:
    scope = _commit_actions.get()
    if scope is None or scope[0] is not conn:
        raise RuntimeError('A ação após o commit exige uma transação gerenciada.')
    scope[1].append(action)


def one(conn, query: str, params: Any = None) -> dict | None:
    _validate_sql_text(query, params)
    return conn.execute(query, params).fetchone()


def all_(conn, query: str, params: Any = None) -> list[dict]:
    _validate_sql_text(query, params)
    return conn.execute(query, params).fetchall()


def insert(conn, table: str, data: dict, returning: str = '*') -> dict:
    _validate_sql_text(table, data, returning)
    cols = list(data.keys())
    q = sql.SQL('insert into {t} ({c}) values ({v}) returning ' + returning).format(
        t=sql.Identifier(table), c=sql.SQL(',').join(map(sql.Identifier, cols)),
        v=sql.SQL(',').join(sql.Placeholder() * len(cols)))
    return conn.execute(q, [data[c] for c in cols]).fetchone()


def update(conn, table: str, row_id: Any, data: dict, returning: str = '*') -> dict | None:
    _validate_sql_text(table, row_id, data, returning)
    if not data:
        return conn.execute(sql.SQL('select * from {t} where id=%s').format(t=sql.Identifier(table)), (row_id,)).fetchone()
    sets = sql.SQL(',').join(sql.SQL('{c}=%s').format(c=sql.Identifier(c)) for c in data)
    q = sql.SQL('update {t} set {s} where id=%s returning ' + returning).format(t=sql.Identifier(table), s=sets)
    return conn.execute(q, [*data.values(), row_id]).fetchone()


def is_invalid_text_db_error(exc: Exception) -> bool:
    """Identifica apenas rejeição de texto inválido/NUL pelo psycopg ou PostgreSQL."""
    if isinstance(exc, (psycopg.errors.UntranslatableCharacter, psycopg.errors.CharacterNotInRepertoire)):
        return True
    return isinstance(exc, psycopg.DataError) and exc.sqlstate is None and 'NUL (0x00)' in str(exc)


def _validate_sql_text(*values) -> None:
    validate_text(values)
    # Json/Jsonb guardam o objeto Python até a adaptação do psycopg.
    pending, seen = list(values), set()
    while pending:
        value = pending.pop()
        if isinstance(value, (Json, Jsonb)):
            validate_text(value.obj)
        elif isinstance(value, (dict, list, tuple)) and id(value) not in seen:
            seen.add(id(value))
            pending.extend(value.values() if isinstance(value, dict) else value)


def audit_event(conn, action: str, table_name: str | None = None, record_id: Any = None,
                reason: str | None = None, details: dict | None = None) -> None:
    """Evento de negócio explícito (além dos triggers de linha)."""
    from psycopg.types.json import Jsonb
    conn.execute(
        "insert into audit_logs(source, action, table_name, record_id, actor_user_id, actor_ip, request_id, reason, details) "
        "values ('app', %s, %s, %s, nullif(current_setting('app.actor_id', true),'')::uuid, "
        "nullif(current_setting('app.actor_ip', true),''), nullif(current_setting('app.request_id', true),''), %s, %s)",
        (action, table_name, str(record_id) if record_id is not None else None, reason, Jsonb(details or {})))
