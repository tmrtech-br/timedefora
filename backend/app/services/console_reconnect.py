"""Quedas de mídia: rede fora das transações; autoridade e crédito sob locks curtos."""
import logging
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import timedelta

from ..core import timeutil
from ..core.db import insert, tx
from ..gamebridge import AdapterError, get_adapter
from . import notifications
from .consoles import console_ref
from .settings_store import get_settings

log = logging.getLogger('locaplay.console_reconnect')
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix='console-status')
_pending = {}
_pending_lock = threading.Lock()
MAX_PENDING = 8


def lock_session(conn, session_id, *, skip_locked=False):
    """Mesma ordem de join: reserva, console, sessão. Worker nunca espera locks."""
    hint = conn.execute('select reservation_id, console_id from game_sessions where id=%s', (session_id,)).fetchone()
    if not hint:
        return None
    suffix = ' for update' + (' skip locked' if skip_locked else '')
    for table, key in [('reservations', hint['reservation_id']), ('consoles', hint['console_id'])]:
        if not conn.execute('select id from ' + table + ' where id=%s' + suffix, (key,)).fetchone():
            return None
    return conn.execute('select * from game_sessions where id=%s' + suffix, (session_id,)).fetchone()


def next_occupant(conn, s):
    r = conn.execute('select * from reservations where id=%s', (s['reservation_id'],)).fetchone()
    nxt = conn.execute("""select min(starts_at) starts_at from reservations where console_id=%s and id<>%s
        and status in ('pending_payment','confirmed','active') and starts_at >= %s
        and not (status='pending_payment' and hold_expires_at <= %s)""",
        (s['console_id'], r['id'], r['starts_at'], timeutil.now())).fetchone()['starts_at']
    tail = max(timedelta(0), r['blocked_until'] - r['ends_at'])
    return r, nxt, tail


def must_release(conn, s, n):
    if not s.get('console_down_since'):
        return False
    _, nxt, tail = next_occupant(conn, s)
    return bool(nxt and n >= nxt - tail)


def incident(conn, s):
    if not conn.execute("select 1 from service_incidents where reservation_id=%s and kind='stream_failure'",
                        (s['reservation_id'],)).fetchone():
        insert(conn, 'service_incidents', {'console_id': s['console_id'], 'reservation_id': s['reservation_id'],
            'kind': 'stream_failure', 'description': 'Queda do vídeo do console durante a sessão; tempo perdido a recuperar.'})
    notifications.notify(conn, str(s['user_id']), 'console_recovery', {},
        dedupe=f"console_recovery:{s['id']}", link=f"/sessoes/{s['reservation_id']}")


def close_on_end(conn, s, n):
    if not s.get('console_down_since'):
        return s
    lost = math.ceil(max(0, (min(n, s['contract_ends_at']) - s['console_down_since']).total_seconds()))
    conn.execute('update session_console_outages set ended_at=%s where session_id=%s and ended_at is null', (n, s['id']))
    return conn.execute("""update game_sessions set console_down_since=null, console_reconnect_deadline=null,
        uncredited_seconds=uncredited_seconds+%s where id=%s returning *""", (lost, s['id'])).fetchone()


def used_seconds(conn, s, n):
    if not s['first_connected_at']:
        return 0
    end = min(n, s['contract_ends_at'])
    lost = conn.execute("""select coalesce(sum(greatest(0, extract(epoch from
        (least(coalesce(ended_at,%s),%s)-greatest(started_at,%s))))),0) seconds
        from session_console_outages where session_id=%s""",
        (n, end, s['first_connected_at'], s['id'])).fetchone()['seconds']
    return max(0, int((end - s['first_connected_at']).total_seconds() - float(lost)))


def apply_console_status(session_id, data, observed_at):
    """Inclui quedas já recuperadas entre duas consultas, sem repetir crédito."""
    if not isinstance(data, dict) or data.get('session_active') is not True:
        return
    if data.get('session_id') and data['session_id'] != str(session_id):
        return
    history = data.get('outages')
    sequence = None
    if isinstance(history, list):
        with tx() as conn:
            seen = {r['agent_sequence'] for r in conn.execute('''select agent_sequence from session_console_outages
                where session_id=%s and ended_at is not null and agent_sequence is not null''', (session_id,)).fetchall()}
        for event in history:
            if not isinstance(event, dict):
                continue
            seq, start, end = event.get('sequence'), event.get('started_seconds_ago'), event.get('ended_seconds_ago')
            if type(seq) is not int or not 0 < seq < 2**63 or type(start) not in (int, float) or not math.isfinite(start) or not 0 <= start <= 86400:
                continue
            if end is None:
                sequence = seq
                continue
            if seq in seen or type(end) not in (int, float) or not math.isfinite(end) or not 0 <= end <= start:
                continue
            completed_at = observed_at - timedelta(seconds=end)
            closed = {'session_active': True, 'streaming': False, 'seconds_without_video': start-end}
            # O intervalo já recuperado é aplicado inteiro sob os mesmos locks: outro worker
            # não pode enxergá-lo aberto e encerrar a sessão entre registrar e compensar.
            with tx() as conn:
                if not _apply_status(session_id, closed, completed_at, sequence=seq, historical=True, existing_conn=conn):
                    return
                if not _apply_status(session_id, {**closed, 'streaming': True}, completed_at,
                                     sequence=seq, historical=True, existing_conn=conn):
                    return
    _apply_status(session_id, data, observed_at, sequence=sequence)


def _apply_status(session_id, data, observed_at, *, sequence=None, historical=False, existing_conn=None):
    """Somente uma resposta de mídia válida pode iniciar a queda; erros de rede são desconhecidos."""
    from . import sessions
    if not isinstance(data, dict) or data.get('session_active') is not True or type(data.get('streaming')) is not bool:
        return True
    if data.get('session_id') and data['session_id'] != str(session_id):
        return True
    seconds = data.get('seconds_without_video')
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
        return True
    with (tx() if existing_conn is None else nullcontext(existing_conn)) as conn:
        s = lock_session(conn, session_id, skip_locked=True)
        if not s:
            return False
        if s['status'] != 'active' or not s['first_connected_at']:
            return True
        if sequence is not None:
            known = conn.execute('select ended_at from session_console_outages where session_id=%s and agent_sequence=%s',
                                 (session_id, sequence)).fetchone()
            if known and known['ended_at'] is not None:
                return True
        if not historical and s['console_observed_at'] and observed_at <= s['console_observed_at']:
            return True
        if get_adapter(s['adapter_method']).simulated:
            return True
        conn.execute('update game_sessions set console_observed_at=greatest(console_observed_at,%s) where id=%s', (observed_at, s['id']))
        if not data['streaming'] and not s['console_down_since']:
            start = max(s['first_connected_at'], s['contract_starts_at'], observed_at - timedelta(seconds=min(seconds, 86400)))
            # Um status atrasado não pode sobrepor uma queda já encerrada.
            previous = conn.execute('select max(ended_at) ended_at from session_console_outages where session_id=%s',
                                    (s['id'],)).fetchone()['ended_at']
            if previous:
                start = max(start, previous)
            if start > observed_at:
                return True
            deadline = start + timedelta(seconds=int(get_settings(conn)['console_reconnect_timeout_seconds']))
            conn.execute('insert into session_console_outages(session_id, started_at, agent_sequence) values (%s,%s,%s)', (s['id'], start, sequence))
            s = conn.execute('update game_sessions set console_down_since=%s, console_reconnect_deadline=%s where id=%s returning *',
                             (start, deadline, s['id'])).fetchone()
            sessions._event(conn, s['id'], 'console_disconnected', {'since': start.isoformat(), 'deadline': deadline.isoformat()})
            notifications.notify(conn, str(s['user_id']), 'console_reconnecting', {'prazo': timeutil.fmt_time(deadline)},
                dedupe=f"console_down:{s['id']}:{start.isoformat()}", link=f"/jogar/{s['id']}")
        if s['console_down_since'] and sequence is not None:
            conn.execute('''update session_console_outages set agent_sequence=%s where session_id=%s
                            and ended_at is null and agent_sequence is null''', (sequence, session_id))
        if s['console_down_since']:
            if observed_at >= s['console_reconnect_deadline'] or must_release(conn, s, observed_at):
                sessions.end_session(conn, s, 'failure')
                return True
            if data['streaming']:
                duration = math.ceil(max(0, (observed_at - s['console_down_since']).total_seconds()))
                r, nxt, tail = next_occupant(conn, s)
                credit = duration
                if nxt:
                    credit = min(credit, max(0, math.floor((nxt - r['blocked_until']).total_seconds())))
                # Holds vencidos não ocupam a agenda, mas ainda participam da constraint de exclusão.
                from . import agent_capacity, scheduling
                agent_id = agent_capacity.for_console(conn, s['console_id'])
                if agent_id is not None:
                    agent_capacity.lock_agent(conn, agent_id)
                scheduling.expire_stale_holds(conn, console_ids=[s['console_id']])
                unavailable = scheduling._busy(conn, s['console_id'], r['blocked_until'],
                                               r['blocked_until'] + timedelta(seconds=credit), r['id'])
                for start, end in unavailable:
                    if end > r['blocked_until']:
                        credit = min(credit, max(0, math.floor((start - r['blocked_until']).total_seconds())))
                # Não gera crédito financeiro por espera que já estava fora do contrato.
                uncredited = min(duration-credit, math.ceil(max(0,
                    (s['contract_ends_at'] - s['console_down_since']).total_seconds())))
                delta = timedelta(seconds=credit)
                conn.execute('update reservations set ends_at=ends_at+%s, blocked_until=blocked_until+%s where id=%s',
                             (delta, delta, r['id']))
                conn.execute('update session_input_tokens set expires_at=expires_at+%s where session_id=%s and revoked_at is null',
                             (delta, s['id']))
                conn.execute('update session_console_outages set ended_at=%s, credited_seconds=%s where session_id=%s and ended_at is null',
                             (observed_at, credit, s['id']))
                s = conn.execute("""update game_sessions set contract_ends_at=contract_ends_at+%s,
                    console_down_since=null, console_reconnect_deadline=null, uncredited_seconds=uncredited_seconds+%s
                    where id=%s returning *""", (delta, uncredited, s['id'])).fetchone()
                sessions._event(conn, s['id'], 'console_reconnected', {'lost_seconds': duration, 'credited_seconds': credit,
                    'uncredited_seconds': uncredited})
                if uncredited:
                    incident(conn, s)
                notifications.notify(conn, str(s['user_id']), 'console_reconnected', {'segundos': credit, 'perdidos': uncredited},
                    dedupe=f"console_back:{s['id']}:{observed_at.isoformat()}", link=f"/jogar/{s['id']}")
        generation = data.get('video_generation')
        if type(generation) is int and 0 <= generation <= 2147483647:
            conn.execute('update game_sessions set console_video_generation=%s where id=%s', (generation, s['id']))
        return True


def resolve_console_outages(n):
    from . import sessions
    with tx() as conn:
        rows = conn.execute("select id from game_sessions where status='active' and console_down_since is not null").fetchall()
    for row in rows:
        with tx() as conn:
            s = lock_session(conn, row['id'], skip_locked=True)
            if s and s['status'] == 'active' and s['console_down_since'] and (
                    n >= s['console_reconnect_deadline'] or must_release(conn, s, n)):
                sessions.end_session(conn, s, 'failure')


def _fetch(ref, session_id, method):
    try:
        res = get_adapter(method).get_stream_status(ref, str(session_id))
        return (res.data if not res.simulated else None), timeutil.now()
    except AdapterError:
        return None, timeutil.now()


def poll_console_sessions(n):
    # Não esperar futures aqui: um agente lento não atrasa o fim contratual de outro console.
    with _pending_lock:
        done = [(sid, future) for sid, future in _pending.items() if future.done()]
        for sid, _ in done:
            del _pending[sid]
    for sid, future in done:
        try:
            data, observed_at = future.result()
            apply_console_status(sid, data, observed_at)
        except Exception:
            log.exception('Falha ao processar status do console')
    resolve_console_outages(n)
    with tx() as conn:
        rows = conn.execute("""select id, console_id, adapter_method from game_sessions where status='active'
            and first_connected_at is not null order by console_status_checked_at nulls first, id""").fetchall()
        candidates = [(s, console_ref(conn, s['console_id'])) for s in rows if not get_adapter(s['adapter_method']).simulated]
    with _pending_lock:
        for s, ref in candidates:
            if len(_pending) >= MAX_PENDING:
                break
            if s['id'] not in _pending:
                _pending[s['id']] = _pool.submit(_fetch, ref, s['id'], s['adapter_method'])
                with tx() as conn:
                    conn.execute('update game_sessions set console_status_checked_at=%s where id=%s', (n, s['id']))
