"""Capacidade garantida por console e intervalo de disponibilidade."""
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta

from ..core import timeutil
from ..core.db import all_, one
from ..core.errors import conflict, not_found
from . import maintenance
from .settings_store import get_settings


def occupancy(spans):
    events = defaultdict(Counter)
    for code, intervals in spans.items():
        for start, end in intervals:
            if start < end:
                events[start][code] += 1
                events[end][code] -= 1
    active = Counter()
    output = []
    previous = None
    for instant, changes in sorted(events.items()):
        codes = sorted(code for code, count in active.items() if count > 0)
        if previous is not None and codes:
            if output and output[-1]['ends_at'] == previous and output[-1]['consoles'] == codes:
                output[-1]['ends_at'] = instant
            else:
                output.append({'starts_at': previous, 'ends_at': instant, 'consoles': codes})
        active.update(changes)
        previous = instant
    return output


def _weekly_intersections(start, end, hours):
    if not hours:
        yield start, end
        return
    day = start.astimezone(timeutil.TZ).date()
    last = end.astimezone(timeutil.TZ).date()
    by_day = defaultdict(list)
    for row in hours:
        by_day[row['weekday']].append(row)
    while day <= last:
        for row in by_day[day.isoweekday() % 7]:
            opens = datetime.combine(day, row['opens_at'], timeutil.TZ)
            closes = datetime.combine(day, row['closes_at'], timeutil.TZ)
            if max(start, opens) < min(end, closes):
                yield max(start, opens), min(end, closes)
        day += timedelta(days=1)


def lock_agent(conn, agent_id):
    conn.execute('select pg_advisory_xact_lock(8152026, hashtext(%s::uuid::text))', (agent_id,))
    row = one(conn, 'select max_simultaneous_consoles from console_agents where id=%s', (agent_id,))
    if not row:
        raise not_found('Agente não encontrado.')
    return row['max_simultaneous_consoles']


AGENT_OF_CONSOLE = """case when c.is_published then coalesce(cfg.agent_id,c.owner_onboarding_agent_id,c.agent_id)
                    else coalesce(c.owner_onboarding_agent_id,cfg.agent_id,c.agent_id) end"""


def for_console(conn, console_id):
    row = one(conn, f"""
        select {AGENT_OF_CONSOLE} as agent_id
        from consoles c left join console_connection_configs cfg on cfg.console_id=c.id where c.id=%s
    """, (console_id,))
    return row['agent_id'] if row else None


def report(conn, agent_id, capacity, *, candidate=None, candidate_hours=None, from_time=None, to_time=None):
    from .scheduling import join_bonus

    now = from_time or timeutil.now()
    settings = get_settings(conn)
    prep = maintenance.preparation_margin(settings)
    tail = timedelta(minutes=int(settings['setup_minutes'])) + join_bonus(settings)
    rows = all_(conn, """
        select c.id, c.code, c.name, c.operating_starts_at, c.operating_ends_at,
               (not c.agent_capacity_released and c.status <> 'disabled' and
                (c.is_published or c.owner_approved_at is not null or c.owner_user_id is null)) as guarantees_capacity
        from consoles c left join console_connection_configs cfg on cfg.console_id=c.id
        where c.deleted_at is null and (
            case when c.is_published then coalesce(cfg.agent_id,c.owner_onboarding_agent_id,c.agent_id)
                 else coalesce(c.owner_onboarding_agent_id,cfg.agent_id,c.agent_id) end = %s
            or c.id = %s)
        order by c.code
        """, (agent_id, candidate))
    spans = defaultdict(list)
    consoles = []
    for row in rows:
        is_candidate = candidate is not None and row['id'] == candidate
        windows = all_(conn, """
            select starts_at, ends_at from console_game_assignments
            where console_id=%s and (status='active' or (%s and status='pending_review')) and ends_at > %s
            """, (row['id'], is_candidate, now - tail))
        hours = all_(conn, 'select weekday, opens_at, closes_at from console_operating_hours where console_id=%s', (row['id'],))
        if is_candidate:
            pending = one(conn, 'select owner_pending from consoles where id=%s', (row['id'],))['owner_pending'] or {}
            proposed = candidate_hours if candidate_hours is not None else pending.get('hours')
            if proposed is not None:
                hours = [{**item, 'opens_at': time.fromisoformat(item['opens_at']),
                          'closes_at': time.fromisoformat(item['closes_at'])} for item in proposed]
        consoles.append({'id': str(row['id']), 'code': row['code'], 'name': row['name'], 'unrestricted_hours': not hours})
        if not row['guarantees_capacity'] and not is_candidate:
            continue
        for window in windows:
            start, end = window['starts_at'], window['ends_at']
            if row['operating_starts_at']:
                start = max(start, row['operating_starts_at'])
            if row['operating_ends_at']:
                end = min(end, row['operating_ends_at'])
            start = max(start, now - tail)
            if to_time is not None:
                end = min(end, to_time + prep)
            if end > start:
                for opens, closes in _weekly_intersections(start, end, hours):
                    blocked_until = closes + tail
                    spans[row['code']].append((max(now, opens - prep),
                                               min(blocked_until, to_time) if to_time else blocked_until))
    if from_time is None:
        commitments = all_(conn, '''
            select c.code, r.starts_at, r.blocked_until from reservations r
            join consoles c on c.id=r.console_id
            left join console_connection_configs cfg on cfg.console_id=c.id
            where (coalesce(cfg.agent_id,c.owner_onboarding_agent_id,c.agent_id)=%s or r.console_id=%s)
              and r.blocked_until>%s and (
                r.status in ('confirmed','active') or
                (r.status='pending_payment' and r.hold_expires_at>%s)
              )
        ''', (agent_id, candidate, now, now))
        for row in commitments:
            spans[row['code']].append((max(now, row['starts_at'] - prep), row['blocked_until']))
    intervals = occupancy(spans)
    peak = max((len(row['consoles']) for row in intervals), default=0)
    return {'capacity': capacity, 'peak': peak, 'consoles': consoles, 'intervals': intervals}


def added_conflicts(result, previous=None):
    for row in result['intervals']:
        count = len(row['consoles'])
        if count <= result['capacity']:
            continue
        start, end = row['starts_at'], row['ends_at']
        cursor = start
        for old in previous['intervals'] if previous else ():
            if old['starts_at'] >= end:
                break
            if old['ends_at'] <= cursor or len(old['consoles']) < count:
                continue
            if cursor < old['starts_at']:
                yield {**row, 'starts_at': cursor, 'ends_at': old['starts_at']}
            cursor = max(cursor, old['ends_at'])
            if cursor >= end:
                break
        if cursor < end:
            yield {**row, 'starts_at': cursor}


def validate(conn, agent_id, *, candidate=None, capacity=None, previous=None, candidate_hours=None):
    if agent_id is None:
        return
    current_capacity = lock_agent(conn, agent_id)
    if candidate is not None and previous is None:
        previous = report(conn, agent_id, current_capacity)
    result = report(conn, agent_id, current_capacity if capacity is None else capacity,
                    candidate=candidate, candidate_hours=candidate_hours)
    conflicts = [
        {**row, 'starts_at': row['starts_at'].isoformat(), 'ends_at': row['ends_at'].isoformat()}
        for row in added_conflicts(result, previous)
    ]
    if conflicts:
        now = timeutil.now()
        baseline = previous or report(conn, agent_id, result['capacity'])
        suggestions = free_bands(baseline, now, now + timedelta(days=7))[:5]
        raise conflict('agent_capacity', 'O agente não tem vagas suficientes nas faixas solicitadas.',
                       agent_id=str(agent_id), console_id=str(candidate) if candidate else None,
                       capacity=result['capacity'], conflicts=conflicts,
                       suggestions=[{key: value.isoformat() for key, value in band.items()} for band in suggestions])
    return result


def snapshot(conn, agent_id):
    if agent_id is not None:
        capacity = lock_agent(conn, agent_id)
        return report(conn, agent_id, capacity)


def require_runtime_slot(conn, console_id, starts, ends, *, exclude=None):
    agent_id = for_console(conn, console_id)
    if agent_id is None:
        return
    capacity = lock_agent(conn, agent_id)
    prep = maintenance.preparation_margin(get_settings(conn))
    start = starts - prep
    if _runtime_conflicts(conn, console_id, agent_id, capacity, start, ends, prep, exclude):
        raise conflict('agent_runtime_capacity', 'A capacidade operacional do agente está indisponível neste horário.',
                       agent_id=str(agent_id), console_id=str(console_id), starts_at=start.isoformat(), ends_at=ends.isoformat())


def runtime_busy(conn, console_id, starts, ends, *, exclude=None):
    agent_id = for_console(conn, console_id)
    if agent_id is None:
        return []
    agent = one(conn, 'select max_simultaneous_consoles from console_agents where id=%s', (agent_id,))
    prep = maintenance.preparation_margin(get_settings(conn))
    conflicts = _runtime_conflicts(conn, console_id, agent_id, agent['max_simultaneous_consoles'],
                                   starts - prep, ends, prep, exclude)
    # O candidato só pode começar depois de liberar também a sua própria preparação.
    return [(row['starts_at'], row['ends_at'] + prep) for row in conflicts]


def runtime_rows(conn, agent_ids, start, ends, prep, exclude=None):
    """Reservas e testes em execução dos agentes no intervalo, agrupados por agente."""
    now = timeutil.now()
    reservations, running = defaultdict(list), defaultdict(list)
    for row in all_(conn, """
        select coalesce(cfg.agent_id,c.owner_onboarding_agent_id,c.agent_id) as agent_id,
               r.console_id, r.starts_at - %s as starts_at, r.blocked_until
        from reservations r
        join consoles c on c.id=r.console_id
        left join console_connection_configs cfg on cfg.console_id=c.id
        where coalesce(cfg.agent_id,c.owner_onboarding_agent_id,c.agent_id)=any(%s)
          and r.id is distinct from %s and r.starts_at-%s < %s and r.blocked_until > %s
          and (r.status in ('confirmed','active') or (r.status='pending_payment' and r.hold_expires_at > %s))
        """, (prep, list(agent_ids), exclude, prep, ends, start, now)):
        reservations[row['agent_id']].append(row)
    for run in all_(conn, '''
        select coalesce(cfg.agent_id,c.owner_onboarding_agent_id,c.agent_id) as agent_id,
               j.console_id, j.started_at from console_diagnostic_runs j
        join consoles c on c.id=j.console_id
        left join console_connection_configs cfg on cfg.console_id=c.id
        where coalesce(cfg.agent_id,c.owner_onboarding_agent_id,c.agent_id)=any(%s)
        and j.status in ('running','cancelling') and j.started_at + interval '20 minutes' > %s
    ''', (list(agent_ids), start)):
        running[run['agent_id']].append(run)
    return reservations, running


def conflict_intervals(reservations, running, console_id, capacity, start, ends):
    """Trechos em que o agente passaria da capacidade se `console_id` usasse [start, ends]."""
    spans = defaultdict(list)
    for row in reservations:
        spans[str(row['console_id'])].append((max(start, row['starts_at']), min(ends, row['blocked_until'])))
    for run in running:
        spans[str(run['console_id'])].append((
            max(start, run['started_at']), min(ends, run['started_at'] + timedelta(minutes=20)),
        ))
    spans[str(console_id)].append((start, ends))
    return [row for row in occupancy(spans) if len(row['consoles']) > capacity]


def _runtime_conflicts(conn, console_id, agent_id, capacity, start, ends, prep, exclude):
    reservations, running = runtime_rows(conn, [agent_id], start, ends, prep, exclude)
    return conflict_intervals(reservations.get(agent_id, []), running.get(agent_id, []),
                              console_id, capacity, start, ends)



def require_diagnostic_slot(conn, console_id):
    agent_id = for_console(conn, console_id)
    if agent_id is None:
        return
    capacity = lock_agent(conn, agent_id)
    now = timeutil.now()
    deadline = now + timedelta(minutes=20)
    guaranteed = report(conn, agent_id, capacity)
    running = all_(conn, '''
        select c.code, j.started_at from console_diagnostic_runs j
        join consoles c on c.id=j.console_id
        left join console_connection_configs cfg on cfg.console_id=c.id
        where coalesce(cfg.agent_id,c.owner_onboarding_agent_id,c.agent_id)=%s
        and j.status in ('running','cancelling') and j.console_id<>%s
    ''', (agent_id, console_id))
    spans = defaultdict(list)
    for band in guaranteed['intervals']:
        for code in band['consoles']:
            spans[code].append((max(now, band['starts_at']), min(deadline, band['ends_at'])))
    for run in running:
        spans[run['code']].append((now, deadline))
    target = one(conn, 'select code from consoles where id=%s', (console_id,))
    spans[target['code']].append((now, deadline))
    require_runtime_slot(conn, console_id, now, deadline)
    if any(len(band['consoles']) > capacity for band in occupancy(spans)):
        raise conflict('agent_capacity', 'Aguarde uma faixa com capacidade livre para iniciar o diagnóstico.',
                       agent_id=str(agent_id), console_id=str(console_id))



def recent_usage(conn, agent_id, capacity):
    end = timeutil.now()
    start = end - timedelta(days=7)
    bands = report(conn, agent_id, capacity, from_time=start, to_time=end)['intervals']
    sessions = all_(conn, '''
        select c.code, s.contract_starts_at, s.contract_ends_at
        from game_sessions s join consoles c on c.id=s.console_id
        left join console_connection_configs cfg on cfg.console_id=c.id
        where coalesce(cfg.agent_id,c.owner_onboarding_agent_id,c.agent_id)=%s
        and s.contract_starts_at < %s and s.contract_ends_at > %s
        and s.first_connected_at is not null
    ''', (agent_id, end, start))
    for band in bands:
        used = {item['code'] for item in sessions if item['contract_starts_at'] < band['ends_at']
                and item['contract_ends_at'] > band['starts_at']}
        band['guaranteed'] = len(band['consoles'])
        band['used_consoles'] = sorted(used)
    return bands


def free_bands(result, start, end):
    free = []
    cursor = start
    for span in result['intervals']:
        if len(span['consoles']) < result['capacity']:
            continue
        opens, closes = max(start, span['starts_at']), min(end, span['ends_at'])
        if closes <= opens:
            continue
        if cursor < opens:
            free.append({'starts_at': cursor, 'ends_at': opens})
        cursor = max(cursor, closes)
    if cursor < end:
        free.append({'starts_at': cursor, 'ends_at': end})
    return free


def report_over_capacity(conn):
    agents = all_(conn, 'select id, name, max_simultaneous_consoles capacity from console_agents order by name')
    result = []
    for agent in agents:
        current = report(conn, agent['id'], agent['capacity'])
        if current['peak'] > agent['capacity']:
            result.append({
                **agent, 'peak': current['peak'],
                'conflicts': list(added_conflicts(current)),
            })
    return result


if __name__ == '__main__':
    import json

    from ..core.db import tx

    with tx() as connection:
        connection.execute('set transaction read only')
        print(json.dumps(report_over_capacity(connection), ensure_ascii=False, indent=2, default=str))
