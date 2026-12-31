"""Acesso ao PostgreSQL/Supabase com pool e transações que registram o ator na auditoria."""
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
import logging
import sys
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
from .context import actor_id_var, actor_ip_var, request_id_var, route_var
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


class _OpenTx:
    __slots__ = ('started', 'site', 'route', 'request_id', 'thread', 'logged')

    def __init__(self, site: str):
        self.started = time.monotonic()
        self.site = site
        self.route = route_var.get() or '-'
        self.request_id = request_id_var.get() or '-'
        self.thread = threading.current_thread().name
        self.logged = False


_open_txs: dict[int, _OpenTx] = {}
_open_txs_lock = threading.Lock()
_watchdog_started = False


_SITE_SKIP_PREFIXES = ('contextlib', 'app.core.db', 'threading', 'concurrent.', 'anyio', 'starlette', 'asyncio')


def _caller_site() -> str:
    """Primeiro quadro fora da infraestrutura (db, contextlib, threadpool): módulo:função:linha, sem SQL nem dados."""
    frame = sys._getframe(1)
    try:
        for _ in range(24):
            if frame is None:
                break
            module = frame.f_globals.get('__name__', '')
            if not module.startswith(_SITE_SKIP_PREFIXES):
                return f'{module}:{frame.f_code.co_name}:{frame.f_lineno}'
            frame = frame.f_back
        return '<desconhecido>'
    finally:
        del frame


def _log_open_tx(entry: _OpenTx, age: float, *, finished: bool) -> None:
    entry.logged = True
    log.warning('Transação %s há %.1f s: handler=%s rota=%s request_id=%s thread=%s',
                'concluída após' if finished else 'ainda aberta', age,
                entry.site, entry.route, entry.request_id, entry.thread)


def scan_open_transactions(now: float | None = None) -> int:
    """Loga (uma vez) transações abertas além do limite. Devolve quantas foram logadas."""
    limit = settings.db_tx_slow_log_seconds
    if limit <= 0:
        return 0
    now = time.monotonic() if now is None else now
    with _open_txs_lock:
        late = [(e, now - e.started) for e in _open_txs.values() if not e.logged and now - e.started >= limit]
        for e, _ in late:
            e.logged = True
    for e, age in late:
        _log_open_tx(e, age, finished=False)
    return len(late)


def _watchdog_loop() -> None:
    while True:
        limit = settings.db_tx_slow_log_seconds
        time.sleep(max(0.5, min(5.0, (limit or 10) / 2)))
        try:
            scan_open_transactions()
        except Exception:
            log.exception('Falha ao varrer transações abertas')


def _ensure_watchdog() -> None:
    global _watchdog_started
    if _watchdog_started:
        return
    with _open_txs_lock:
        if _watchdog_started:
            return
        _watchdog_started = True
    threading.Thread(target=_watchdog_loop, name='db-tx-watchdog', daemon=True).start()


def _tx_guard_sql(idle_ms: int | None, lock_ms: int | None) -> tuple[str, list[str]]:
    """set_config(..., true) = SET LOCAL: vale só nesta transação, então é seguro atrás de pooler em modo transação."""
    # Parâmetro explícito sempre é aplicado (0 = sem limite, inclusive acima do valor da role, migration 109);
    # sem parâmetro vale o padrão do ambiente, e 0 no ambiente apenas não define nada.
    idle = settings.db_tx_idle_timeout_ms if idle_ms is None else idle_ms
    lock = settings.db_tx_lock_timeout_ms if lock_ms is None else lock_ms
    sql_parts, params = '', []
    if idle > 0 or idle_ms is not None:
        sql_parts += ", set_config('idle_in_transaction_session_timeout', %s, true)"
        params.append(str(int(idle)))
    if lock > 0 or lock_ms is not None:
        sql_parts += ", set_config('lock_timeout', %s, true)"
        params.append(str(int(lock)))
    return sql_parts, params


def table_exists(conn, table: str, probe: Callable[[], bool]) -> bool:
    """Tabelas vêm de migrations e não somem em execução: guarda só o "existe", por conexão, e poupa uma ida."""
    known = getattr(conn, '_tdf_tables', None)
    if isinstance(known, set) and table in known:
        return True
    found = probe()
    if found:
        if not isinstance(known, set):
            known = conn._tdf_tables = set()
        known.add(table)
    return found


@contextmanager
def _begin_with_next_statement(conn, scope: ExitStack) -> Iterator[None]:
    """Card 485: abre a transação em `scope` e envia o BEGIN na mesma ida da consulta feita neste bloco.

    Erro do BEGIN ou da consulta aparece ao sair do bloco, e `scope` desfaz a transação. Usa
    psycopg.Transaction direto porque conn.transaction() dentro de um pipeline abre outros pipelines em
    volta do corpo. Sem suporte a pipeline (libpq antiga ou conexão substituta), abre como antes."""
    if isinstance(conn, psycopg.Connection) and psycopg.Pipeline.is_supported():
        with conn.pipeline():
            scope.enter_context(psycopg.Transaction(conn))
            yield
    else:
        scope.enter_context(conn.transaction())
        yield


@contextmanager
def tx(actor_id: str | UUID | None = None, *, heartbeat: bool = False,
       exclusive_lifecycle: bool = False, idle_timeout_ms: int | None = None,
       lock_timeout_ms: int | None = None) -> Iterator[psycopg.Connection]:
    """Abre transação; define app.actor_id/app.actor_ip/app.request_id para os triggers de auditoria.

    Também aplica, só nesta transação, idle_in_transaction_session_timeout e lock_timeout: se a thread dona
    da conexão parar (cliente/agente caiu no meio do handler), o servidor encerra a sessão e libera os locks
    em vez de segurá-los indefinidamente. Jobs legitimamente longos passam `idle_timeout_ms`/`lock_timeout_ms`
    (0 = sem limite, também sobre o valor da role). A espera pela barreira advisory (primeiro statement) NÃO é
    limitada por lock_timeout: o limite só vale a partir do statement seguinte."""
    actions: list[Callable[[], None]] = []
    pool = get_heartbeat_pool() if heartbeat else get_pool()
    wait_start = time.monotonic()
    entered = False
    guard_sql, guard_params = _tx_guard_sql(idle_timeout_ms, lock_timeout_ms)
    watch = settings.db_tx_slow_log_seconds > 0
    entry = _OpenTx(_caller_site()) if watch else None
    key = id(actions)
    try:
        with pool.connection() as conn:
            entered = True
            wait_ms = (time.monotonic() - wait_start) * 1000
            if wait_ms >= _POOL_WAIT_WARN_MS:
                log.warning('Espera no pool de conexões: %.1f ms (max_size=%s)', wait_ms, pool.max_size)
            if entry is not None:
                entry.started = time.monotonic()
                with _open_txs_lock:
                    _open_txs[key] = entry
                _ensure_watchdog()
            try:
                with ExitStack() as scope:
                    # Antes de qualquer lock de usuário/console/sessão. Operações normais
                    # compartilham a barreira; só a transação curta de exclusão é exclusiva.
                    lock = 'pg_advisory_xact_lock' if exclusive_lifecycle else 'pg_advisory_xact_lock_shared'
                    with _begin_with_next_statement(conn, scope):
                        # Mesma consulta do set_config: a barreira não acrescenta ida ao banco por transação.
                        conn.execute(
                            f"select {lock}(1052026), set_config('app.actor_id', %s, true), "
                            "set_config('app.actor_ip', %s, true), set_config('app.request_id', %s, true)" + guard_sql,
                            (str(actor_id or actor_id_var.get() or ''), actor_ip_var.get() or '',
                             request_id_var.get() or '', *guard_params))
                    token = _commit_actions.set((conn, actions))
                    try:
                        yield conn
                    finally:
                        _commit_actions.reset(token)
            finally:
                if entry is not None:
                    with _open_txs_lock:
                        _open_txs.pop(key, None)
                    age = time.monotonic() - entry.started
                    if not entry.logged and age >= settings.db_tx_slow_log_seconds:
                        _log_open_tx(entry, age, finished=True)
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
    for index, action in enumerate(actions, 1):
        try:
            action()
        except Exception as exc:
            # A transação já foi confirmada. Não registrar mensagens ou traceback,
            # que podem conter dados privados, nem impedir as demais ações.
            log.error('Falha em ação pós-commit: posição=%s tipo=%s', index, type(exc).__name__)


def after_commit(conn: psycopg.Connection, action: Callable[[], None]) -> None:
    scope = _commit_actions.get()
    if scope is None or scope[0] is not conn:
        raise RuntimeError('A ação após o commit exige uma transação gerenciada.')
    scope[1].append(action)


@contextmanager
def isolated_savepoint(conn):
    """Desfaz também callbacks registrados dentro de um savepoint revertido."""
    scope = _commit_actions.get()
    actions = scope[1] if scope is not None and scope[0] is conn else None
    mark = len(actions) if actions is not None else 0
    try:
        with conn.transaction():
            yield
    except Exception:
        if actions is not None:
            del actions[mark:]
        raise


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
    row = conn.execute(q, [data[c] for c in cols]).fetchone()
    _catalog_write(conn, table)
    return row


# Escritas por estes helpers invalidam o cache de catálogo (card 340 C) depois do commit.
_CATALOG_TABLES = frozenset({'games', 'console_game_assignments', 'game_platforms', 'game_genres'})


def _catalog_write(conn, table: str) -> None:
    if table in _CATALOG_TABLES:
        from ..services.catalog import invalidate_after_commit
        invalidate_after_commit(conn)


def update(conn, table: str, row_id: Any, data: dict, returning: str = '*') -> dict | None:
    _validate_sql_text(table, row_id, data, returning)
    if not data:
        return conn.execute(sql.SQL('select * from {t} where id=%s').format(t=sql.Identifier(table)), (row_id,)).fetchone()
    sets = sql.SQL(',').join(sql.SQL('{c}=%s').format(c=sql.Identifier(c)) for c in data)
    q = sql.SQL('update {t} set {s} where id=%s returning ' + returning).format(t=sql.Identifier(table), s=sets)
    row = conn.execute(q, [*data.values(), row_id]).fetchone()
    _catalog_write(conn, table)
    return row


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
