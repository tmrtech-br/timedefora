"""Processa lotes de diagnóstico fora do ciclo de sessões."""
import logging
import threading
from datetime import timedelta

from psycopg.types.json import Jsonb

from .core import security, timeutil
from .core.context import actor_id_var
from .core.db import audit_event, one, tx
from .core.db_egress import observed
from .core.idle_backoff import IdleBackoff
from .core.deps import Principal
from .core.errors import AppError, forbidden
from .core.permissions import action_key, effective_permissions_sql, is_allowed
from .routers.admin import PairIn, run_diagnostic_batch
from .services import agent_capacity, operational_leases
from .services.settings_store import use_worker_settings_cache

log = logging.getLogger('locaplay.diagnostics')


def _claim():
    now = timeutil.now()
    with tx() as conn:
        conn.execute('''
            update console_diagnostic_runs set status=case when status='cancelling' then 'cancelled' else 'failed' end,
              pairing_code_enc=null, finished_at=%s,
              error='Execução interrompida. Inicie um novo diagnóstico.'
            where status in ('running','cancelling') and started_at<%s
        ''', (now, now - timedelta(minutes=20)))
        conn.execute('''
            update console_diagnostic_runs set status='failed', pairing_code_enc=null,
              finished_at=%s, error='O prazo de espera na fila do diagnóstico venceu. Inicie um novo diagnóstico.'
            where status='queued' and created_at <= %s
        ''', (now, now - timedelta(minutes=20)))
    operational_leases.recover_diagnostics()
    while True:
        with tx() as conn:
            job = one(conn, '''
                select j.id, j.console_id from console_diagnostic_runs j
                where j.status='queued' and (j.retry_after is null or j.retry_after <= %s) and not exists (
                    select 1 from game_sessions s where s.console_id=j.console_id and s.status in ('ready','active')
                )
                order by j.created_at limit 1 for update of j skip locked
            ''', (now,))
            if not job:
                return None
            conn.execute('select id from consoles where id=%s for update', (job['console_id'],))
            busy = one(conn, """select 1 from game_sessions where console_id=%s and agent_cleanup_pending
                                union all select 1 from console_preparations where console_id=%s
                                and attempt_until > clock_timestamp() limit 1""", (job['console_id'], job['console_id']))
            if busy:
                conn.execute('update console_diagnostic_runs set retry_after=%s where id=%s',
                             (now + timedelta(seconds=15), job['id']))
                continue
            try:
                agent_capacity.require_diagnostic_slot(conn, job['console_id'])
            except AppError as exc:
                if exc.code not in ('agent_capacity', 'agent_runtime_capacity'):
                    raise
                conn.execute('''
                    update console_diagnostic_runs set retry_after=%s, error=%s where id=%s
                ''', (now + timedelta(seconds=15), exc.message, job['id']))
                continue
            return one(conn, '''
                update console_diagnostic_runs set status='running', started_at=%s, retry_after=null, error=null where id=%s
                returning id, console_id, requested_by, pairing_code_enc, test_type
            ''', (now, job['id']))


def _principal(conn, actor_id, console_id=None, *, staff_level='admin', permission=None) -> Principal:
    row = one(conn, '''
        select u.*, ''' + effective_permissions_sql('u.id') + ''' overrides,
          coalesce((select array_agg(r.code) from role_assignments ra join roles r on r.id=ra.role_id
                    where ra.user_id=u.id and ra.revoked_at is null),'{}') roles
        from users u
        where u.id=%s and u.deleted_at is null and u.status='active'
    ''', (actor_id,))
    if not row:
        raise forbidden()
    p = Principal(str(actor_id), '', row['username'], row['full_name'], row['email'], row['status'],
                  bool(row['email_verified_at']), roles=set(row['roles']), permissions=row['overrides'])
    if p.has(staff_level) and is_allowed(p.permissions, 'level:'+staff_level, 'menu:consoles',
                                       permission or action_key('POST', '/admin/consoles/{cid}/diagnostic-runs')):
        return p
    # Proprietário testando o próprio console depois da aprovação da equipe.
    if console_id and one(conn, '''select 1 from consoles where id=%s and owner_user_id=%s and owner_approved_at is not null
                                   and deleted_at is null''', (console_id, actor_id)):
        return p
    raise forbidden()


@observed('worker.diagnostics')
def process_one() -> bool:
    job = _claim()
    if not job:
        return False
    actor = str(job['requested_by'])
    status, error = 'completed', None

    def save_result(result):
        with tx(actor) as conn:
            conn.execute('''
                update console_diagnostic_runs set results=results || %s
                where id=%s and status='running'
            ''', (Jsonb([result]), job['id']))

    try:
        with tx(actor) as conn:
            p = _principal(conn, job['requested_by'], job['console_id'])
        body = PairIn(code=security.decrypt(job['pairing_code_enc'])) if job['pairing_code_enc'] else None
        token = actor_id_var.set(actor)
        try:
            run_diagnostic_batch(job['console_id'], body, p, save_result, test_type=job['test_type'], run_id=job['id'])
        finally:
            actor_id_var.reset(token)
    except AppError as exc:
        status, error = 'failed', exc.message
    except Exception:
        status, error = 'failed', 'A execução foi interrompida. Consulte os logs da aplicação.'
        log.exception('Falha no diagnóstico (execução=%s)', job['id'])
    with tx(actor) as conn:
        finished = one(conn, '''
            update console_diagnostic_runs set status=case when status='cancelling' then 'cancelled' else %s end,
                error=case when status='cancelling' then null else %s end, pairing_code_enc=null, finished_at=%s
            where id=%s and status in ('running','cancelling') returning status
        ''', (status, error, timeutil.now(), job['id']))
        if finished:
            audit_event(conn, 'console.diagnostics_finished', 'console_diagnostic_runs', job['id'],
                        details={'status': finished['status'], 'console_id': str(job['console_id'])})
    operational_leases.cleanup_diagnostic(job['id'])
    return True


_wake = threading.Event()
IDLE_BASE_INTERVAL = 3.0
IDLE_MAX_INTERVAL = 8.0


def wake_diagnostics() -> None:
    """Novo diagnóstico enfileirado neste processo: acorda o worker sem esperar o intervalo ocioso."""
    _wake.set()


class DiagnosticWorker(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name='locaplay-diagnostics')
        self._stopping = threading.Event()

    def run(self):
        use_worker_settings_cache()
        backoff = IdleBackoff(IDLE_BASE_INTERVAL, IDLE_MAX_INTERVAL)
        while not self._stopping.is_set():
            _wake.clear()  # antes de consultar: um wake durante o ciclo não se perde
            try:
                if process_one():
                    backoff.next_wait(True)
                    continue
            except Exception:
                log.exception('Falha na fila de diagnósticos.')
            # Ocioso: 3 s -> 8 s. Fila nova acorda na hora; a retomada de retry_after espera no máximo o teto.
            if self._stopping.is_set():
                break
            _wake.wait(backoff.next_wait(False))

    def stop(self):
        self._stopping.set()
        _wake.set()
