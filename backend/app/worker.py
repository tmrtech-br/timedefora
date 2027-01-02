"""Worker de agendamento (roda dentro da API ou separado: `python -m app.worker`).

Usa advisory lock do PostgreSQL para que apenas UMA instância execute por vez.
Cada etapa é idempotente (dedupe de notificações, estados verificados com FOR UPDATE).
"""
import logging
import threading
import time
from contextlib import contextmanager
from datetime import timedelta

import psycopg

from . import turn
from .config import settings
from .core import timeutil
from .core.db import close_pool, get_pool, insert, tx
from .core.db_egress import observed
from .diagnostic_worker import DiagnosticWorker
from .gamebridge import AdapterError, get_adapter
from .services import agent_incidents, console_power, console_profiles, forced_end, maintenance, notifications, operational_leases, owner_payouts, payments, payout_deadline, preparation, retained_values, scheduling, sessions, streamer_applications, streamer_partnership, streamer_retention, streamer_terms, stripe_gateway, support_attachments
from .services.consoles import console_ref
from .services.settings_store import get_settings, use_worker_settings_cache
from .services.console_reconnect import ConsoleStatusWorker, defer_time_up, lock_session
from .services.title_catalog import schedule_weekly_sync
from .services.account_deletion import process_cleanup
from .services import psapp_cleanup, psapp_inventory, worker_isolation
from .services import payout_discounts, streamer_review_auto, streamer_review_notices

log = logging.getLogger('locaplay.worker')
LOCK_KEY = 815_2026
SLOW_STEP_MS = 1000.0
SLOW_TICK_MS = 2000.0
# Card 485: com o banco remoto quase todo ciclo passa de SLOW_TICK_MS. Sem erro e abaixo do alerta, um aviso a
# cada SLOW_TICK_LOG_SECONDS (com a contagem dos omitidos) em vez de um por ciclo.
SLOW_TICK_ALERT_MS = 10_000.0
SLOW_TICK_LOG_SECONDS = 300.0
_slow_tick_logged = float('-inf')
_slow_ticks_suppressed = 0
# Resumo de tempo por etapa (AUD-029): um por intervalo, nunca por ciclo. Sai como WARNING porque a API em
# produção não mostra INFO.
METRICS_LOG_INTERVAL_SECONDS = 300.0
_METRICS_MAX_STEPS = 64
_metrics_lock = threading.Lock()
_metrics_started = time.monotonic()
_metrics_ticks = 0
_metrics_tick_total_ms = 0.0
_metrics_tick_max_ms = 0.0
_metrics_steps: dict[str, dict[str, float | int]] = {}


def _remind_before_start(conn, n) -> int:
    count = 0
    rows = conn.execute(
        """select r.*, g.title, c.name console_name, coalesce(np.reminder_minutes, '{15,10,5,1}') mins
           from reservations r join games g on g.id=r.game_id join consoles c on c.id=r.console_id
           left join notification_preferences np on np.user_id=r.user_id
           where r.status='confirmed' and r.starts_at > %s and r.starts_at <= %s""",
        (n, n + timedelta(minutes=15, seconds=30))).fetchall()
    for r in rows:
        remaining = (r['starts_at'] - n).total_seconds() / 60
        thresholds = sorted(set(r['mins']) | {5})
        due = [m for m in thresholds if remaining <= m]
        if not due:
            continue
        m = min(due)  # envia só o aviso mais próximo (evita rajada de avisos atrasados)
        pos = conn.execute('select position from queue_entries where reservation_id=%s', (r['id'],)).fetchone()
        notifications.notify(conn, str(r['user_id']), f'turn_soon_{m}', {
            'minutos': m, 'jogo': r['title'], 'console': r['console_name'], 'duracao': f"{r['minutes']} minutos",
            'posicao': pos['position'] if pos else '—', 'inicio_previsto': timeutil.fmt_time(r['starts_at']),
            'fim_previsto': timeutil.fmt_time(r['ends_at'])},
            dedupe=f"soon:{r['id']}:{m}:{int(r['starts_at'].timestamp())}", link=f"/sessoes/{r['id']}", template='turn_soon')
        count += 1
    return count


def _prepare_upcoming(n) -> int:
    with tx() as conn:
        rows = conn.execute("""select r.id from reservations r
                               left join console_preparations p on p.reservation_id=r.id
                               where r.status='confirmed' and r.starts_at <= %s
                                 and (r.ends_at > %s or p.status='pending')
                                 and coalesce(p.status, 'pending')='pending'
                               order by r.starts_at""", (n + preparation.lead(conn), n)).fetchall()
    done = 0
    for r in rows:
        try:
            preparation.ensure_now(r['id'])
            done += 1
        except Exception:
            log.exception('Falha ao preparar reserva %s', r['id'])
    return done


def _start_due_sessions(n) -> int:
    with tx() as conn:
        rows = conn.execute("""select r.id, r.console_id, g.title from reservations r join games g on g.id=r.game_id
                               left join console_preparations p on p.reservation_id=r.id
                               where r.status='confirmed' and r.starts_at <= %s and (r.ends_at > %s or p.status='pending')
                               order by r.starts_at""", (n, n)).fetchall()
    count = 0
    for candidate in rows:
        try:
            with tx() as conn:
                if payments.full_refund_pending(conn, candidate['id']):
                    continue
            if preparation.ensure_now(candidate['id']) != 'ready':
                continue
            from .services import psapp_inventory
            psapp_inventory.ensure_fresh_background(candidate['console_id'])   # sem esperar: o preparo usa o último sucesso
            with tx() as conn:
                maintenance.lock(conn, shared=True)
                conn.execute('select id from consoles where id=%s for update', (candidate['console_id'],))
                r = conn.execute("""select r.* from reservations r join console_preparations p on p.reservation_id=r.id
                                    where r.id=%s and r.console_id=%s and r.status='confirmed'
                                    and r.starts_at <= %s and p.status='ready' for update of r skip locked""",
                                 (candidate['id'], candidate['console_id'], n)).fetchone()
                if not r:
                    continue
                if payments.full_refund_pending(conn, r['id']):
                    continue
                if preparation.blocked_by_maintenance(conn, r):
                    preparation.defer_for_maintenance(conn, r, n)
                    continue
                busy = conn.execute("select 1 from game_sessions where console_id in (select public.physical_console_ids(%s)) and status in ('ready','active')",
                                    (r['console_id'],)).fetchone()
                if busy:
                    continue
                session = sessions.prepare_session(conn, r)
                notifications.notify(conn, str(r['user_id']), 'turn_ready', {
                    'jogo': candidate['title'], 'duracao': f"{r['minutes']} minutos",
                    'fim_previsto': timeutil.fmt_time(session['contract_ends_at']),
                }, dedupe=f"ready:{r['id']}", link=f"/sessoes/{r['id']}")
            count += 1
        except Exception:
            log.exception('Falha ao iniciar reserva %s', candidate['id'])
    return count


def _resolve_maintenance_reservations(conn, n) -> None:
    maintenance.lock(conn, shared=True)
    if maintenance.status(conn)['state'] != 'active':
        return
    window = maintenance.booking_block(conn)
    if window is None:
        return
    lead = preparation.lead(conn)
    rows = conn.execute("""select * from reservations where status='confirmed'
                           and starts_at <= %s and blocked_until > %s
                           order by starts_at for update skip locked""", (n + lead, window[0])).fetchall()
    for r in rows:
        with worker_isolation.item(conn, 'reserva', r['id']):
            if maintenance.intersects(window, r['starts_at'] - lead, r['blocked_until']):
                preparation.defer_for_maintenance(conn, r, n)


def _end_expired_sessions(conn, n, *, session_id=None, process_sessions=True, process_unserved=True) -> int:
    rows = conn.execute("""select * from game_sessions where status in ('ready','active') and contract_ends_at <= %s
                           and console_down_since is null and (%s::uuid is null or id=%s)""", (n, session_id, session_id)).fetchall() if process_sessions else []
    ended = 0
    for s in rows:
        with worker_isolation.item(conn, 'sessão', s['id']):
            r_hint = conn.execute('select * from reservations where id=%s', (s['reservation_id'],)).fetchone()
            blocked_replacement = False
            if r_hint and r_hint.get('rescheduled_from'):
                from .services import refund_obligations
                blocked_replacement = refund_obligations.chain_blocked(conn, r_hint['id'])
            s = lock_session(conn, s['id'], skip_locked=True)
            if not s or s['status'] not in ('ready', 'active') or s['contract_ends_at'] > n or s['console_down_since']:
                continue
            if defer_time_up(s, n):
                continue
            if not s['first_connected_at'] and (blocked_replacement or payments.full_refund_pending(conn, s['reservation_id'])):
                r = conn.execute('select * from reservations where id=%s', (s['reservation_id'],)).fetchone()
                payments.resolve_pending_refund_reservation(conn, r)
                sessions.end_session(conn, s, 'admin')
                ended += 1
                continue
            sessions.end_session(conn, s, 'time_up' if s['first_connected_at'] else 'no_show',
                                 'expired' if s['first_connected_at'] else 'ended')
            ended += 1
    # Reserva confirmada cujo intervalo passou SEM sessão: com o console pronto, a sessão teria sido liberada (e a
    # ausência é tratada acima). Sem sessão = o console nunca ficou pronto → falha do sistema, não ausência do jogador.
    # (preparação ainda em andamento fica de fora: o tempo do cliente nem começou)
    if not process_unserved:
        return ended
    pending = conn.execute("""select * from reservations where status='confirmed' and ends_at <= %s
                            order by id""", (n,)).fetchall()
    for r in pending:
        with worker_isolation.item(conn, 'reserva', r['id']):
            if r.get('rescheduled_from'):
                from .services import refund_obligations
                blocked = refund_obligations.chain_blocked(conn, r['id'])
                r = conn.execute('select * from reservations where id=%s', (r['id'],)).fetchone()
            else:
                r = conn.execute("select * from reservations where id=%s for update skip locked", (r['id'],)).fetchone()
                blocked = False
            if r and r['status'] == 'confirmed' and (blocked or payments.full_refund_pending(conn, r['id'])):
                payments.resolve_pending_refund_reservation(conn, r)
                ended += 1
    unserved = conn.execute("""select r.* from reservations r
                               where r.status='confirmed' and r.ends_at <= %s
                                 and not exists (select 1 from console_preparations p where p.reservation_id=r.id and p.status='pending')
                                 and not exists (select 1 from game_sessions s where s.reservation_id=r.id)
                               for update of r skip locked""", (n,)).fetchall()
    for r in unserved:
        with worker_isolation.item(conn, 'reserva', r['id']):
            r = conn.execute("""update reservations set status='needs_resolution',
                resolution_notes=case when player_count=2 then
                    'O console não foi preparado a tempo. Seu tempo não foi consumido: a equipe vai tratar a resolução.'
                else 'O console não foi preparado a tempo. Seu tempo não foi consumido: '
                    'a equipe vai remarcar ou reembolsar a reserva.' end where id=%s returning *""", (r['id'],)).fetchone()
            outcome = None
            if r.get('player_count', 1) == 2:
                from .services import recovery
                outcome = recovery.refund_multiplayer_failure(conn, r)
            scheduling.recompute_queue(conn, r['console_id'])
            if not outcome or outcome.get('status') != 'free_cancelled':
                event = 'multiplayer_preparation_failed' if r.get('player_count', 1) == 2 else 'needs_resolution'
                notifications.notify(conn, str(r['user_id']), event, {'codigo': r['code']},
                                     dedupe=f"needs_resolution:{r['id']}", link='/sessoes')
            preparation.notify_staff(conn, 'staff_incident', {'incidente': 'Reserva sem console preparado',
                                                              'detalhe': f"Reserva {r['code']}: o intervalo terminou sem o console ficar pronto."},
                                     dedupe=f"staff_unserved:{r['id']}", link='/admin/reservas')
            ended += 1
    return ended


def _end_expired_sessions_isolated(n) -> int:
    """Cada sessão confirma isoladamente, liberando suas travas antes da próxima."""
    with tx() as conn:
        rows = conn.execute("""select id from game_sessions where status in ('ready','active')
            and contract_ends_at <= %s and console_down_since is null order by id""", (n,)).fetchall()
    ended = 0
    for row in rows:
        try:
            with tx() as conn:
                count = _end_expired_sessions(conn, n, session_id=row['id'], process_unserved=False)
            ended += count
        except Exception as error:
            log.error('Falha ao encerrar sessão (%s); ela será tentada no próximo ciclo.', type(error).__name__)
            try:
                with tx() as conn:
                    preparation.notify_staff(conn, 'staff_incident', {
                        'incidente': 'Falha no encerramento automático',
                        'detalhe': f"Verificar sessão {row['id']}; o processamento será repetido."},
                        dedupe=f"worker-item:sessão:{row['id']}", link='/admin/sessoes')
            except Exception as notify_error:
                log.error('Não foi possível registrar alerta de falha do worker (%s).', type(notify_error).__name__)
    with tx() as conn:
        ended += _end_expired_sessions(conn, n, process_sessions=False)
    return ended


def _session_warnings(conn, n) -> None:
    st = get_settings(conn)
    rows = conn.execute("""select s.*, g.title from game_sessions s join reservations r on r.id=s.reservation_id
                           join games g on g.id=r.game_id where s.status='active' and s.contract_ends_at > %s
                           and s.contract_ends_at <= %s""", (n, n + timedelta(seconds=601))).fetchall()
    for s in rows:
        left = (s['contract_ends_at'] - n).total_seconds()
        due = [w for w in st['session_end_warnings_seconds'] if left <= w]
        if due:
            w = min(due)
            label = f'{w // 60} minuto(s)' if w >= 60 else f'{w} segundos'
            notifications.notify(conn, str(s['user_id']), 'session_ending', {'restante': label, 'jogo': s['title']},
                                 dedupe=f"ending:{s['id']}:{w}", link=f"/jogar/{s['id']}")


def _console_health(conn, n) -> None:
    st = get_settings(conn)
    timeout = timedelta(seconds=int(st['agent_heartbeat_timeout_seconds']))
    rows = conn.execute("""select c.id, c.status, c.code, cfg.method, ag.id agent_id, ag.is_simulated, ag.last_heartbeat_at,
                                  exists (
                                      select 1
                                      from service_incidents i
                                      where i.console_id = c.id
                                        and i.kind = 'agent_offline'
                                        and i.resolved_at is null
                                        and i.reservation_id is null
                                        and i.created_by is null
                                  ) as has_open_agent_offline
                           from consoles c join console_connection_configs cfg on cfg.console_id=c.id
                           left join console_agents ag on ag.id=cfg.agent_id
                           where c.deleted_at is null and cfg.validated_at is not null
                             and c.status in ('online','degraded','offline')""").fetchall()
    online_consoles = []
    for c in rows:
        ok, simulated, err = False, False, None
        if c['method'] == 'simulated':
            ref = console_ref(conn, c['id'])
            try:
                res = get_adapter('simulated').health_check(ref)
                ok, simulated, err = res.ok, True, (None if res.ok else res.message)
            except AdapterError as e:
                err = e.message
            if c['agent_id']:
                conn.execute("update console_agents set last_heartbeat_at=%s, status='online' where id=%s and is_simulated", (n, c['agent_id']))
        else:
            ok = bool(c['last_heartbeat_at'] and n - c['last_heartbeat_at'] <= timeout)
            err = None if ok else 'Sem heartbeat do ConsoleAgent'
            if not ok and c['agent_id']:
                conn.execute("""update console_agents set status='offline'
                                 where id=%s and status<>'offline' and last_heartbeat_at < %s""",
                             (c['agent_id'], n - timeout))
        conn.execute("""insert into console_health_samples(console_id, agent_id, status, simulated, error) values (%s,%s,%s,%s,%s)""",
                     (c['id'], c['agent_id'], 'online' if ok else 'offline', simulated, err))
        if ok and c['has_open_agent_offline']:
            online_consoles.append(c['id'])
        new_status = 'online' if ok else 'offline'
        if new_status != c['status']:
            from .services.catalog import invalidate_after_commit  # import tardio: evita ciclo
            invalidate_after_commit(conn)  # cache do catálogo (card 340 C)
            conn.execute('update consoles set status=%s where id=%s', (new_status, c['id']))
            if not ok and not conn.execute("select 1 from service_incidents where console_id=%s and resolved_at is null and kind='agent_offline'",
                                           (c['id'],)).fetchone():
                insert(conn, 'service_incidents', {'console_id': c['id'], 'kind': 'agent_offline',
                                                   'description': f"Console {c['code']} sem comunicação: {err}",
                                                   'started_at': n})
                active = conn.execute("select s.user_id, s.id from game_sessions s where s.console_id=%s and s.status in ('ready','active')",
                                      (c['id'],)).fetchall()
                for a in active:
                    notifications.notify(conn, str(a['user_id']), 'console_failure', {'console': c['code']},
                                         dedupe=f"console_failure:{a['id']}", link='/suporte')
    if online_consoles:
        try:
            with conn.transaction():
                agent_incidents.close_for_consoles(conn, online_consoles, n, trigger='console_health')
        except Exception as error:  # noqa: BLE001 - falha no fechamento não desfaz saúde dos consoles
            log.warning('Falha ao encerrar incidentes agent_offline em console_health (%s).', type(error).__name__)
    # Limpeza de amostras antigas (plano gratuito do Supabase: 500 MB)
    conn.execute('delete from console_health_samples where checked_at < %s', (n - timedelta(days=7),))


@contextmanager
def _tick_lock():
    # Conexão dedicada à trava: nenhuma etapa a usa, então uma etapa que derrube a própria conexão não solta a trava.
    with get_pool().connection() as conn:
        acquired = conn.execute('select pg_try_advisory_lock(%s) ok', (LOCK_KEY,)).fetchone()['ok']
        try:
            yield acquired
        finally:
            if acquired:
                try:
                    conn.execute('select pg_advisory_unlock(%s)', (LOCK_KEY,))
                except psycopg.Error as exc:
                    # Conexão perdida já soltou a trava no servidor; o restante do ciclo (estornos etc.) segue.
                    log.warning('event=worker.lock_lost type=%s', type(exc).__name__)


def _record_step_duration(out: dict, name: str, started: float) -> float:
    elapsed_ms = round(max(0.0, (time.perf_counter() - started) * 1000.0), 2)
    durations = out.setdefault('step_durations_ms', {})
    durations[name] = round(durations.get(name, 0.0) + elapsed_ms, 2)
    if elapsed_ms >= SLOW_STEP_MS:
        log.warning('event=worker.step_slow step=%s duration_ms=%.2f', name, elapsed_ms)
    return elapsed_ms


def _step(out: dict, name: str, fn, *args):
    started = time.perf_counter()
    try:
        return fn(*args)
    except Exception:
        log.exception('Falha na etapa %s do worker', name)
        out[f'{name}_error'] = True
        return None
    finally:
        _record_step_duration(out, name, started)


def _format_top_steps(durations: dict[str, float], limit: int = 5) -> str:
    ranked = sorted(durations.items(), key=lambda item: item[1], reverse=True)[:limit]
    return ','.join(f'{name}={ms:.2f}ms' for name, ms in ranked) or 'nenhuma'


def _log_slow_tick(total_ms: float, steps: int, errors: int, top: str) -> None:
    global _slow_tick_logged, _slow_ticks_suppressed
    now = time.monotonic()
    with _metrics_lock:
        if not errors and total_ms < SLOW_TICK_ALERT_MS and now - _slow_tick_logged < SLOW_TICK_LOG_SECONDS:
            _slow_ticks_suppressed += 1
            level, suppressed = logging.DEBUG, _slow_ticks_suppressed
        else:
            level, suppressed = logging.WARNING, _slow_ticks_suppressed
            _slow_tick_logged, _slow_ticks_suppressed = now, 0
    log.log(level, 'event=worker.tick_slow total_ms=%.2f steps=%d errors=%d suppressed=%d top=%s',
            total_ms, steps, errors, suppressed, top)


def _finalize_tick_metrics(out: dict, tick_started: float) -> None:
    global _metrics_started, _metrics_ticks, _metrics_tick_total_ms, _metrics_tick_max_ms
    total_ms = round(max(0.0, (time.perf_counter() - tick_started) * 1000.0), 2)
    durations = out.setdefault('step_durations_ms', {})
    out['tick_duration_ms'] = total_ms
    error_count = sum(1 for key, value in out.items() if key.endswith('_error') and value is True)
    top = _format_top_steps(durations)
    if total_ms >= SLOW_TICK_MS:
        _log_slow_tick(total_ms, len(durations), error_count, top)
    else:
        log.debug('event=worker.tick total_ms=%.2f steps=%d errors=%d top=%s',
                  total_ms, len(durations), error_count, top)

    summary_line = None
    now_mono = time.monotonic()
    with _metrics_lock:
        _metrics_ticks += 1
        _metrics_tick_total_ms += total_ms
        if total_ms > _metrics_tick_max_ms:
            _metrics_tick_max_ms = total_ms
        for name, ms in durations.items():
            key = name if (name in _metrics_steps or len(_metrics_steps) < _METRICS_MAX_STEPS) else '<overflow>'
            bucket = _metrics_steps.setdefault(key, {'count': 0, 'errors': 0, 'total_ms': 0.0, 'max_ms': 0.0, 'last_ms': 0.0})
            bucket['count'] = int(bucket['count']) + 1
            if out.get(f'{name}_error') is True:
                bucket['errors'] = int(bucket['errors']) + 1
            bucket['total_ms'] = round(float(bucket['total_ms']) + ms, 2)
            if ms > float(bucket['max_ms']):
                bucket['max_ms'] = ms
            bucket['last_ms'] = ms
        if now_mono - _metrics_started >= METRICS_LOG_INTERVAL_SECONDS:
            avg_ms = _metrics_tick_total_ms / _metrics_ticks if _metrics_ticks else 0.0
            slowest = sorted(
                ((name, float(stats['max_ms']), float(stats['total_ms']) / max(1, int(stats['count'])))
                 for name, stats in _metrics_steps.items()),
                key=lambda item: item[1],
                reverse=True,
            )[:5]
            top_window = ','.join(f'{name}=max:{mx:.2f}ms/avg:{avg:.2f}ms' for name, mx, avg in slowest) or 'nenhuma'
            summary_line = (
                f'event=worker.metrics_summary ticks={_metrics_ticks} '
                f'avg_tick_ms={avg_ms:.2f} max_tick_ms={_metrics_tick_max_ms:.2f} top={top_window}'
            )
            _metrics_started = now_mono
            _metrics_ticks = 0
            _metrics_tick_total_ms = 0.0
            _metrics_tick_max_ms = 0.0
            _metrics_steps.clear()
    if summary_line is not None:
        log.warning(summary_line)


def step_metrics_snapshot() -> dict:
    """Retorna retrato somente-leitura das durações medidas no worker (AUD-029)."""
    with _metrics_lock:
        steps = {
            name: {
                'count': int(stats['count']),
                'errors': int(stats['errors']),
                'total_ms': round(float(stats['total_ms']), 2),
                'avg_ms': round(float(stats['total_ms']) / max(1, int(stats['count'])), 2),
                'max_ms': round(float(stats['max_ms']), 2),
                'last_ms': round(float(stats['last_ms']), 2),
            }
            for name, stats in _metrics_steps.items()
        }
        return {
            'ticks': _metrics_ticks,
            'avg_tick_ms': round(_metrics_tick_total_ms / _metrics_ticks, 2) if _metrics_ticks else 0.0,
            'max_tick_ms': round(_metrics_tick_max_ms, 2),
            'steps': steps,
        }


def reset_step_metrics() -> None:
    global _metrics_started, _metrics_ticks, _metrics_tick_total_ms, _metrics_tick_max_ms
    global _slow_tick_logged, _slow_ticks_suppressed
    with _metrics_lock:
        _slow_tick_logged, _slow_ticks_suppressed = float('-inf'), 0
        _metrics_started = time.monotonic()
        _metrics_ticks = 0
        _metrics_tick_total_ms = 0.0
        _metrics_tick_max_ms = 0.0
        _metrics_steps.clear()


@observed('worker.scheduler')
def tick() -> dict:
    n = timeutil.now()
    out = {}
    with _tick_lock() as acquired:
        if not acquired:
            return {'skipped': 'outra instância executando'}
        tick_started = time.perf_counter()
        freed: set = set()
        profile_started = time.perf_counter()
        try:
            with tx() as conn:
                deadlines = console_profiles.expire_deadlines(conn, n)
                out['profile_deadlines_expired'] = deadlines['expired']
                out['profile_deadlines_failed'] = deadlines['failed']
        except Exception:
            log.exception('Falha no levantamento dos prazos de adequação')
            out['profile_deadlines_error'] = True
        finally:
            _record_step_duration(out, 'profile_deadlines', profile_started)

        def _run_expire_holds():
            expired: set = set()
            with tx() as conn:
                count = scheduling.expire_stale_holds(conn, expired_consoles=expired)
            freed.update(expired)
            out['holds_expired'] = count

        _step(out, 'expire_stale_holds', _run_expire_holds)

        def _run_maintenance():
            with tx() as conn:
                _resolve_maintenance_reservations(conn, n)

        _step(out, 'resolve_maintenance_reservations', _run_maintenance)

        def _run_forced_end():
            with tx() as conn:
                out['sessions_force_ended'] = forced_end.end_due(conn, n)

        _step(out, 'end_refunded_sessions', _run_forced_end)

        def _run_end_sessions():
            out['sessions_ended'] = _end_expired_sessions_isolated(n)

        _step(out, 'end_expired_sessions', _run_end_sessions)
    _step(out, 'dispatch_agent_cleanup', sessions.dispatch_agent_cleanup)
    # Card 422: medição (rede) e avisos do teto TURN, fora das travas de reserva.
    _step(out, 'turn_measurement', turn.refresh_measurement)
    _step(out, 'turn_budget_alerts', turn.check_budget_alerts)
    # Fora de _tick_lock e das transações/travas de reserva: apenas despacha I/O em segundo plano.
    out['inventory_refreshes'] = _step(out, 'inventory_refresh', psapp_inventory.refresh_due)
    orphan_started = time.perf_counter()
    try:
        operational_leases.recover_orphans()
    except Exception:
        log.warning('Falha na recuperação de concessão ociosa; ciclo continua.')
        out['orphan_cleanup_error'] = True
    finally:
        _record_step_duration(out, 'orphan_cleanup', orphan_started)
    prep_started = time.perf_counter()
    try:
        for recover in (operational_leases.recover_preparations, operational_leases.recover_unleased_preparations):
            try:
                recover()
            except Exception:
                log.warning('Falha na etapa de recuperação de preparo; ciclo continua.')
                out['preparation_cleanup_error'] = True
    finally:
        _record_step_duration(out, 'preparation_cleanup', prep_started)
    for console_id in freed:
        _step(out, 'standby_after_cancel', console_power.standby_after_cancel, console_id)
    prepared = _step(out, 'prepare_upcoming', _prepare_upcoming, n)
    if 'prepare_upcoming_error' not in out:
        out['consoles_prepared'] = prepared
    started = _step(out, 'start_due_sessions', _start_due_sessions, n)
    if 'start_due_sessions_error' not in out:
        out['sessions_started'] = started
    with _tick_lock() as acquired:
        if not acquired:
            _finalize_tick_metrics(out, tick_started)
            return out

        def _run_recompute_queue():
            with tx() as conn:
                consoles = conn.execute("""select distinct console_id from reservations where status in ('confirmed','active')
                                           or (status in ('completed','no_show','expired','cancelled') and updated_at > %s)
                                           union select console_id from queue_entries where status in ('waiting','next','playing')""",
                                        (n - timedelta(minutes=5),)).fetchall()
                for c in consoles:
                    scheduling.recompute_queue(conn, c['console_id'])

        _step(out, 'recompute_queue', _run_recompute_queue)

        def _run_payouts():
            # Repasses: agenda 24 horas após a sessão e envia pelo provedor (ou fila manual). dispatch() chama o
            # provedor (rede) em loop dentro desta transação; se o servidor a encerrasse por ociosidade o envio já
            # feito seria desfeito e o repasse reenviado (pagamento duplicado). Por isso sem timeout de ociosidade.
            with tx(idle_timeout_ms=0) as conn:
                scheduled = owner_payouts.schedule_due(conn, n)
                dispatched = owner_payouts.dispatch(conn, n)
            out['payouts_scheduled'] = scheduled
            out['payouts_dispatched'] = dispatched

        _step(out, 'payouts', _run_payouts)

        def _run_reminders():
            with tx() as conn:
                reminders = _remind_before_start(conn, n)
                _session_warnings(conn, n)
            out['reminders'] = reminders

        _step(out, 'reminders', _run_reminders)

        def _run_console_health():
            with tx() as conn:
                _console_health(conn, n)

        _step(out, 'console_health', _run_console_health)
        emails = _step(out, 'emails', notifications.process_deliveries)
        if 'emails_error' not in out:
            out['emails'] = emails
    refunds = _step(out, 'refunds_dispatched', payments.dispatch_refunds)
    if 'refunds_dispatched_error' not in out:
        out['refunds_dispatched'] = refunds
    reconciled = _step(out, 'reconcile_pending', payments.reconcile_pending)
    if 'reconcile_pending_error' not in out:
        out['reconciled'] = reconciled
    # Card 597: em thread própria; sem chave de teste do Stripe nada é iniciado.
    _step(out, 'stripe_reconcile', lambda: stripe_gateway.reconcile_in_background() and None)
    # Cards 604 e 601: entrada em vigor dos Termos do Streamer e aviso da regra de maioridade.
    _step(out, 'streamer_terms_effective', streamer_terms.promote_due)
    def _payout_rule_notice():
        with tx() as conn:
            if not conn.execute("select 1 from global_settings where key='card665_rollout_notified'").fetchone():
                payout_deadline.notify_terms_rollout(conn)
    _step(out, 'payout_rule_notice', _payout_rule_notice)
    _step(out, 'streamer_terms_notice', streamer_retention.announce_adult_terms)
    _step(out, 'streamer_partnership', streamer_partnership.run)   # card 666: pausa de 30 dias e aviso de saída
    _step(out, 'streamer_review_notices', streamer_review_notices.run)
    _step(out, 'streamer_review_auto', streamer_review_auto.run)
    _step(out, 'payout_discounts', payout_discounts.advance_due)   # card 661: prazos vencidos
    # Card 656: avisos de valor retido aos 30, 180 e 335 dias (no máximo uma vez por hora).
    _step(out, 'retained_values', retained_values.run_due)
    # Card 601: apaga candidaturas vencidas (sem confirmação, sem decisão, aprovadas, recusadas e duplicadas).
    _step(out, 'streamer_applications', streamer_applications.purge_due)
    # Card 601: confirmações de e-mail que ficaram sem envio (cota ou falha).
    _step(out, 'streamer_confirmations', streamer_applications.send_pending)
    # Card 612: resumo diário das candidaturas para a equipe (entra na fila de e-mails).
    _step(out, 'streamer_digest', streamer_applications.send_digest)
    def _reconcile_psn_operations():
        from .routers import psn_accounts
        with tx() as conn:
            candidates = psn_accounts.due_recovery_ids(conn)
        if not candidates:
            return 0
        return psn_accounts.reconcile_pending_actions(account_ids=candidates)
    psn_reconciled = _step(out, 'psn_operations_reconcile', _reconcile_psn_operations)
    if 'psn_operations_reconcile_error' not in out:
        out['psn_operations_reconciled'] = psn_reconciled
    # Card 513: repete a remoção do token do PlayStation App até o agente confirmar.
    removed = _step(out, 'psapp_token_cleanup', psapp_cleanup.run)
    if 'psapp_token_cleanup_error' not in out:
        out['psapp_tokens_removed'] = removed
    purged = _step(out, 'support_attachments_purge', support_attachments.purge_expired, n)
    if 'support_attachments_purge_error' not in out:
        out['support_attachments_purged'] = purged
    def _purge_ai():
        from .services import ai_chat
        with tx() as conn:
            return ai_chat.purge_expired(conn)
    ai_purged = _step(out, 'ai_chat_purge', _purge_ai)
    if 'ai_chat_purge_error' not in out:
        out['ai_chat_purged'] = ai_purged
    def _ai_auto():
        from .services import ai_assist
        return ai_assist.auto_reply_pending()
    ai_auto = _step(out, 'ai_auto_reply', _ai_auto)
    if 'ai_auto_reply_error' not in out:
        out['ai_auto_replied'] = ai_auto
    cleanup = _step(out, 'account_deletion_cleanup', process_cleanup)
    if 'account_deletion_cleanup_error' not in out:
        out['account_deletion_cleanup'] = cleanup
    def _purge_access_records():
        with tx() as conn:
            return conn.execute('select public.access_records_purge() as count').fetchone()['count']
    access_purged = _step(out, 'access_records_purge', _purge_access_records)
    if 'access_records_purge_error' not in out:
        out['access_records_purged'] = access_purged
    if settings.audit_retention_enabled:
        def _audit_retention():
            # Uma transação curta por ciclo; nenhuma varredura de lotes na mesma transação.
            with tx() as conn:
                conn.execute("set local statement_timeout = '3s'")
                conn.execute("set local lock_timeout = '500ms'")
                return conn.execute('select public.audit_retention_batch() as count').fetchone()['count']
        out['audit_retention_deleted'] = _step(out, 'audit_retention', _audit_retention)
    catalog = _step(out, 'title_catalog', schedule_weekly_sync)
    if 'title_catalog_error' not in out:
        out['title_catalog'] = catalog
    _finalize_tick_metrics(out, tick_started)
    return out


class WorkerThread(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name='locaplay-worker')
        self._stopping = threading.Event()
        self._diagnostics = DiagnosticWorker()
        self._console_status = ConsoleStatusWorker()
        from .services.spectator_transport import RevocationWorker
        self._spectator_revocations = RevocationWorker()

    def run(self):
        use_worker_settings_cache()  # leituras repetidas dos parâmetros por ciclo (card 340 E); rollback por env
        self._diagnostics.start()
        self._console_status.start()
        self._spectator_revocations.start()
        try:
            while not self._stopping.is_set():
                try:
                    tick()
                except Exception:  # noqa: BLE001 — o worker não pode morrer; erro vai para o log
                    log.exception('Falha no ciclo do worker')
                forced_end.wake.wait(forced_end.wait_seconds(settings.worker_interval_seconds))
                forced_end.wake.clear()
        finally:
            self._spectator_revocations.request_stop()
            self._spectator_revocations.join(timeout=1)
            self._console_status.stop()
            self._diagnostics.stop()

    def request_stop(self):
        self._stopping.set()
        forced_end.wake.set()
        self._spectator_revocations.request_stop()
        self._console_status.request_stop()
        self._diagnostics.stop()

    def stop(self):
        self.request_stop()
        self._console_status.stop()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    settings.validate()
    import signal
    worker = WorkerThread()
    signal.signal(signal.SIGTERM, lambda *_: worker.request_stop())
    try:
        worker.run()  # Mesmo ciclo e mesmos filhos do modo embutido na API.
    except KeyboardInterrupt:
        worker.stop()
    finally:
        close_pool()
