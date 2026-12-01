"""Estado e janela de manutenção compartilhados pelo agendamento e pela API."""
from datetime import datetime, timedelta

from psycopg.types.json import Jsonb

from ..core import timeutil
from ..core.db import audit_event
from ..core.errors import conflict, unprocessable
from .settings_store import get_settings

KEY = 'system_maintenance'
DEFAULT_MESSAGE = 'Estamos realizando uma manutenção. Tente acessar novamente mais tarde.'


def lock(conn, *, shared=False):
    operation = 'pg_advisory_xact_lock_shared' if shared else 'pg_advisory_xact_lock'
    conn.execute(f'select {operation}(%s)', (50502026,))


def status(conn):
    row = conn.execute('select value from global_settings where key=%s', (KEY,)).fetchone()
    if not row:
        return {'state': 'off'}
    data = row['value']
    now = timeutil.now()
    starts = datetime.fromisoformat(data['starts_at'])
    ends = datetime.fromisoformat(data['ends_at'])
    if now >= ends and not data['immediate']:
        return {'state': 'off'}
    return {**data, 'state': 'scheduled' if now < starts else 'active',
            'overdue': now >= ends}


def preparation_margin(settings):
    key = 'prep_lead_minutes' if settings['prewake_enabled'] else 'setup_minutes'
    return timedelta(minutes=max(1, int(settings[key])))


def booking_block(conn):
    current = status(conn)
    if current['state'] == 'off':
        return None
    starts = datetime.fromisoformat(current['starts_at'])
    if current['overdue']:
        return starts, None
    # Um início imediatamente após o término ainda precisa de tempo de preparação.
    ends = datetime.fromisoformat(current['ends_at']) + preparation_margin(get_settings(conn))
    return starts, ends


def intersects(window, starts, ends):
    return window is not None and window[0] < ends and (window[1] is None or starts < window[1])


def require_booking_open(conn):
    from ..core.errors import AppError

    lock(conn, shared=True)
    current = status(conn)
    if current['state'] == 'active':
        raise AppError(503, 'maintenance', current['message'],
                       {'ends_at': current['ends_at'], 'overdue': current['overdue']})
    return current


def save(conn, starts, ends, message, *, extend=False):
    lock(conn)
    now = timeutil.now()
    current = status(conn)
    if extend and current['state'] == 'off':
        raise conflict('maintenance_inactive', 'Não há manutenção para alterar.')
    if not extend and current['state'] != 'off':
        raise conflict('maintenance_exists', 'Já existe uma manutenção programada ou ativa.')
    immediate = current['immediate'] if extend else starts is None
    start = datetime.fromisoformat(current['starts_at']) if extend else starts or now
    if start.utcoffset() is None or ends.utcoffset() is None:
        raise unprocessable('maintenance_period', 'Informe datas com fuso e um período válido.')
    if ends.astimezone(timeutil.TZ) < start.astimezone(timeutil.TZ):
        raise unprocessable('maintenance_period', 'A data e hora final não podem ser anteriores à data e hora inicial.')
    if ends <= max(now, start) or (not extend and start < now):
        raise unprocessable('maintenance_period', 'Informe datas com fuso e um período válido.')
    conflicts = conn.execute("""
        select r.code, u.username as player, c.code as console, r.starts_at, r.blocked_until
        from reservations r
        join users u on u.id=r.user_id
        join consoles c on c.id=r.console_id
        where ((r.starts_at - %s < %s and r.blocked_until > %s and
                (r.status in ('confirmed','active') or
                 (r.status='needs_resolution' and (r.resolution_maintenance_start is distinct from %s::timestamptz or not %s)) or
                 (r.status='pending_payment' and r.hold_expires_at > %s)))
               or exists (select 1 from game_sessions s where s.reservation_id=r.id
                          and s.status in ('ready','active') and s.contract_starts_at < %s
                          and s.contract_ends_at > %s)
               or (r.status in ('confirmed','active') and r.starts_at < %s and
                   exists (select 1 from console_preparations p where p.reservation_id=r.id
                           and p.status='pending' and r.blocked_until > %s)))
        order by r.starts_at, r.code
        """, (preparation_margin(get_settings(conn)), ends, max(start, now), start, extend, now,
              ends, max(start, now), ends, max(start, now))).fetchall()
    if conflicts:
        raise conflict('maintenance_conflicts', 'Há compromissos no período.', conflicts=[
            {**row, 'starts_at': row['starts_at'].isoformat(), 'blocked_until': row['blocked_until'].isoformat()}
            for row in conflicts
        ])
    value = {'starts_at': start.isoformat(), 'ends_at': ends.isoformat(), 'immediate': immediate,
             'message': message.strip() or DEFAULT_MESSAGE}
    conn.execute('insert into global_settings(key,value) values (%s,%s) on conflict (key) do update set value=excluded.value',
                 (KEY, Jsonb(value)))
    audit_event(conn, 'maintenance.changed' if extend else 'maintenance.created', 'global_settings', KEY, details=value)
    return status(conn)


def stop(conn):
    lock(conn)
    current = status(conn)
    if current['state'] != 'off':
        conn.execute('delete from global_settings where key=%s', (KEY,))
        action = 'maintenance.cancelled' if current['state'] == 'scheduled' else 'maintenance.ended'
        audit_event(conn, action, 'global_settings', KEY, details=current)
    return {'state': 'off'}
