"""MOTOR DE DISPONIBILIDADE, FILA E RESERVAS (módulo crítico).

Regra central: para confirmar uma reserva com início S, duração D na janela [A, B):
    S >= A  e  S + D <= B  e  sem conflito com reservas/holds/sessões/manutenção/setup.
B é exclusivo para INICIAR; uma sessão pode TERMINAR exatamente em B.

Concorrência: as linhas dos consoles candidatos são bloqueadas (SELECT ... FOR UPDATE) e
os guards do aparelho físico no PostgreSQL são a garantia final contra overbooking entre jogos e cadastros.
"""
import copy
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import psycopg
from psycopg.types.json import Jsonb

from ..config import settings as app_settings
from ..core.booking_duration import MINIMUM_BOOKING_MINUTES, validate_booking_minutes
from ..core import public_cache, timeutil
from ..core.db import after_commit, audit_event, get_pool, insert
from ..core.errors import AppError, bad_request, conflict, forbidden, not_found, unprocessable
from . import agent_capacity, game_offerings, legal, maintenance, mel0049_gate, notifications, owner_terms, payout_deadline, psapp_flow
from .settings_store import disabled_platforms, get_settings

OCCUPYING = ('pending_payment', 'confirmed', 'active')


@dataclass
class Slot:
    console_id: str
    console_code: str
    console_name: str
    assignment_id: str
    window_start: datetime
    window_end: datetime
    start: datetime
    end: datetime
    blocked_until: datetime


MAX_RESERVATION_MINUTES = 2_147_483_647  # coluna reservations.minutes (integer)
MAX_PRICE_CENTS = 2_147_483_647  # coluna reservations.price_cents (integer)


def fits_window(start: datetime, minutes: int, a: datetime, b: datetime) -> bool:
    """S >= A e S + D <= B (fim B exclusivo para início)."""
    return a <= start < b and timedelta(minutes=minutes) <= b - start


def expire_stale_holds(conn, console_ids: list | None = None, expired_consoles: set | None = None) -> int:
    """Expira reservas não pagas. `expired_consoles` (opcional) recebe os consoles liberados."""
    n = timeutil.now()
    q = "select id, user_id, console_id from reservations where status='pending_payment' and hold_expires_at <= %s"
    params: list = [n]
    if console_ids:
        q += ' and console_id in (select public.physical_console_ids(x) from unnest(%s::uuid[]) x)'
        params.append(console_ids)
    rows = conn.execute(q + ' for update skip locked', params).fetchall()
    for r in rows:
        conn.execute("update reservations set status='expired' where id=%s", (r['id'],))
        conn.execute("update reservation_holds set released_at=%s, release_reason='expired' where reservation_id=%s and released_at is null", (n, r['id']))
        conn.execute("update coupon_redemptions set status='released' where reservation_id=%s", (r['id'],))
        conn.execute("update payments set status='expired' where reservation_id=%s and status in ('created','pending')", (r['id'],))
        notifications.notify(conn, str(r['user_id']), 'hold_expired', {}, dedupe=f"hold_expired:{r['id']}", link='/sessoes')
        if expired_consoles is not None and r['console_id']:
            expired_consoles.add(r['console_id'])
    return len(rows)


def game_sellable(conn, game: dict) -> None:
    if game is None or game['deleted_at'] or game['status'] != 'published':
        raise not_found('Jogo indisponível.')
    if game.get('is_coming_soon'):
        raise AppError(409, 'coming_soon', 'Este jogo chega em breve: ainda não está disponível para reserva.')
    if not get_settings(conn).get('game_image_rights_enabled'):
        return   # parâmetro "Direitos de imagem e licença" desligado: a venda não exige licença comercial
    if game['commercial_license_status'] != 'authorized' and not (game['is_demo'] and app_settings.allow_demo_sales):
        raise AppError(409, 'not_licensed', 'Este jogo ainda não está liberado para exploração comercial.')


PLATFORM_OWNER_LABEL = 'Time de Fora'
MULTIPLE_OWNERS_LABEL = 'Vários proprietários'


def console_owner_label(console: dict) -> str | None:
    """Nome público do proprietário de um console; nunca expõe IDs nem dados pessoais."""
    if console.get('owner_user_id') is None:
        return PLATFORM_OWNER_LABEL
    username = (console.get('owner_username') or '').strip()
    return username or None


def game_owner_label(consoles: list[dict]) -> str | None:
    """Resumo público de proprietário para o card do jogo a partir dos consoles elegíveis."""
    if not consoles:
        return None
    distinct_owners = {str(c['owner_user_id']) if c.get('owner_user_id') is not None else None for c in consoles}
    if len(distinct_owners) > 1:
        return MULTIPLE_OWNERS_LABEL
    return console_owner_label(consoles[0])


def eligible_consoles(conn, game_id, console_id=None, lock: bool = False) -> list[dict]:
    """Consoles publicados, validados e online que possuem vínculo ativo do jogo ainda não encerrado."""
    q = f"""select c.id, c.code, c.name, c.platform_id, c.owner_user_id, c.operating_starts_at, c.operating_ends_at,
                   nullif(btrim(u.username), '') owner_username
           from consoles c
           join console_connection_configs cfg on cfg.console_id=c.id
           left join users u on u.id=c.owner_user_id and u.deleted_at is null
           where c.deleted_at is null and c.is_published and c.status='online' and cfg.validated_at is not null
             and cfg.method <> 'unconfigured'
             and (c.owner_user_id is null or exists (
                 select 1 from owner_console_rates rate where rate.console_id=c.id and not rate.paused
             ))
             and exists (select 1 from console_game_assignments a where a.console_id=c.id and (%s::uuid is null or a.game_id=%s)
                         and a.status='active' and a.ends_at > %s and {game_offerings.recognized_sql()})
             and not exists (select 1 from platforms pl where pl.id=c.platform_id and pl.code = any(%s))"""
    params: list = [game_id, game_id, timeutil.now(), disabled_platforms(conn)]
    if mel0049_gate.storage_present(conn):
        q += ' and ' + mel0049_gate.sale_guard_sql()
    policy_id = owner_terms.sale_policy_id(conn)
    if policy_id is not None:
        q += """ and (c.owner_user_id is null or exists (
            select 1 from policy_acceptances pa where pa.user_id=c.owner_user_id
            and pa.policy_id=%s and pa.context='owner_enrollment'))"""
        params.append(policy_id)
    if console_id:
        q += ' and c.id=%s'
        params.append(console_id)
    q += ' order by c.id' + (' for update of c' if lock else '')
    rows = conn.execute(q, params).fetchall()
    from app.services import stripe_readiness
    rows = [row for row in rows if not stripe_readiness.required(conn, row['owner_user_id']) or not conn.execute(
        "select 1 from stripe_accounts where user_id=%s and status='restricted'", (row['owner_user_id'],)).fetchone()]
    # BUG-0105: PS5 sem o vínculo do PlayStation App completo não recebe reservas (o preparo nunca rodaria).
    rows = [row for row in rows if psapp_flow.console_link_ready(conn, row['id'])]
    if lock and rows:
        ids = {row['id'] for row in rows}
        mel0049_gate.lock_for_sale(conn, ids)
        game_offerings.lock_recognition(conn, ids)
        # A aprovação pode ter mudado enquanto aguardávamos as travas.
        rows = [row for row in eligible_consoles(conn, game_id, console_id) if row['id'] in ids]
    return rows


def recovery_queue_slots(conn, minutes: int) -> list[tuple[dict, Slot]]:
    """Todas as filas publicadas: lê janelas em lote e agenda/capacidade uma vez por console."""
    st, n = get_settings(conn), timeutil.now()
    horizon = n + timedelta(days=int(st['booking_horizon_days']))
    setup, extra = int(st['setup_minutes']), join_bonus(st)
    block = timedelta(minutes=minutes + setup) + extra
    consoles = eligible_consoles(conn, None)
    if not consoles:
        return []
    windows = conn.execute(f'''select a.*, g.title, g.slug, g.cover_url from console_game_assignments a
        join games g on g.id=a.game_id where a.console_id=any(%s) and a.status='active'
        and a.ends_at>%s and a.starts_at<%s and g.status='published' and g.deleted_at is null
        and {game_offerings.recognized_sql()}
        order by a.console_id, a.game_id, a.starts_at''', ([c['id'] for c in consoles], n, horizon)).fetchall()
    by_console = {}
    for window in windows:
        by_console.setdefault(window['console_id'], []).append(window)
    out = []
    for c in consoles:
        busy = _busy(conn, c['id'], n, horizon + block)
        hours = _hours(conn, c['id'])
        seen = set()
        for w in by_console.get(c['id'], []):
            if w['game_id'] in seen:
                continue
            start = max(n + timedelta(minutes=int(st['queue_lead_minutes'])), w['starts_at'])
            end = min(w['ends_at'], horizon)
            if c['operating_starts_at']:
                start, end = max(start, c['operating_starts_at']), min(end, c['operating_ends_at'])
            start = _first_free_start(_ceil_minute(start), end, minutes, setup, extra, hours, busy)
            if start is None:
                continue
            seen.add(w['game_id'])
            out.append((w, Slot(str(c['id']), c['code'], c['name'], str(w['id']), w['starts_at'], w['ends_at'],
                                start, start + timedelta(minutes=minutes), start + block)))
    return out


def lock_consoles_for_capacity(conn, console_ids) -> None:
    conn.execute('select id from consoles where id=any(%s) order by id for update', (list(console_ids),)).fetchall()
    mel0049_gate.lock_for_sale(conn, console_ids)
    agents = {agent_capacity.for_console(conn, cid) for cid in console_ids}
    for agent_id in sorted(agents - {None}):
        agent_capacity.lock_agent(conn, agent_id)


def _busy(conn, console_id, a: datetime, b: datetime, exclude_reservation=None, *, agent_intervals=None) -> list[tuple[datetime, datetime]]:
    """Retorna bloqueios do console e agente; opcionalmente expõe os do agente para reuso."""
    rows = conn.execute(
        """select starts_at s, blocked_until e from reservations where console_id in (select public.physical_console_ids(%s)) and status = any(%s)
             and not (status='pending_payment' and hold_expires_at <= %s)
             and starts_at < %s and blocked_until > %s and id is distinct from %s
           union all
           select starts_at, ends_at from blackout_windows where console_id in (select public.physical_console_ids(%s)) and status='active' and starts_at < %s and ends_at > %s
           union all
           select greatest(s.contract_starts_at, %s), s.contract_ends_at from game_sessions s
             where s.console_id in (select public.physical_console_ids(%s)) and s.status in ('ready','active') and s.contract_ends_at > %s
           union all
           select %s::timestamptz, %s::timestamptz + (p.attempt_until-clock_timestamp())
             from console_preparations p where p.console_id in (select public.physical_console_ids(%s))
             and p.reservation_id is distinct from %s and p.attempt_until>clock_timestamp()
           order by 1""",
        (console_id, list(OCCUPYING), timeutil.now(), b, a, exclude_reservation, console_id, b, a,
         timeutil.now(), console_id, a, timeutil.now(), timeutil.now(), console_id, exclude_reservation)).fetchall()
    intervals = [(r['s'], r['e']) for r in rows]
    window = maintenance.booking_block(conn)
    if window:
        intervals.append((window[0], b if window[1] is None else window[1]))
    agent_busy = agent_capacity.runtime_busy(conn, console_id, a, b, exclude=exclude_reservation)
    if agent_intervals is not None:
        agent_intervals.extend(agent_busy)
    intervals.extend(agent_busy)
    return sorted(intervals)


def _hours(conn, console_id) -> list[dict]:
    return conn.execute('select weekday, opens_at, closes_at from console_operating_hours where console_id=%s', (console_id,)).fetchall()


def _within_hours(hours: list[dict], start: datetime, end: datetime) -> bool:
    if not hours:
        return True
    ls, le = timeutil.local(start), timeutil.local(end)
    wd = (ls.isoweekday() % 7)  # 0=domingo
    for h in hours:
        if h['weekday'] != wd:
            continue
        o = ls.replace(hour=h['opens_at'].hour, minute=h['opens_at'].minute, second=0, microsecond=0)
        c = ls.replace(hour=h['closes_at'].hour, minute=h['closes_at'].minute, second=0, microsecond=0)
        if ls >= o and le <= c:
            return True
    return False


def _clip_to_hours(hours: list[dict], start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """Partes de um intervalo de um mesmo dia dentro do horário de funcionamento (mesma regra de _within_hours)."""
    if not hours:
        return [(start, end)]
    ls = timeutil.local(start)
    wd = ls.isoweekday() % 7  # 0=domingo
    out = []
    for h in sorted((h for h in hours if h['weekday'] == wd), key=lambda h: h['opens_at']):
        o = ls.replace(hour=h['opens_at'].hour, minute=h['opens_at'].minute, second=0, microsecond=0)
        c = ls.replace(hour=h['closes_at'].hour, minute=h['closes_at'].minute, second=0, microsecond=0)
        a, b = max(start, o), min(end, c)
        if a < b:
            out.append((a, b))
    return out


def _subtract_intervals(start, end, busy):
    cursor = start
    result = []
    for a, b in sorted(busy):
        if b <= cursor or a >= end:
            continue
        if a > cursor:
            result.append((cursor, min(a, end)))
        cursor = max(cursor, b)
        if cursor >= end:
            break
    if cursor < end:
        result.append((cursor, end))
    return result


def _next_opening(hours: list[dict], t: datetime, minutes: int) -> datetime | None:
    """Primeiro instante >= t em que cabe uma sessão de `minutes` dentro do horário de funcionamento."""
    lt = timeutil.local(t)
    for day in range(0, 8):
        d = (lt + timedelta(days=day)) if day == 0 else (lt + timedelta(days=day)).replace(hour=0, minute=0, second=0, microsecond=0)
        wd = d.isoweekday() % 7
        for h in sorted((h for h in hours if h['weekday'] == wd), key=lambda h: h['opens_at']):
            o = d.replace(hour=h['opens_at'].hour, minute=h['opens_at'].minute, second=0, microsecond=0)
            c = d.replace(hour=h['closes_at'].hour, minute=h['closes_at'].minute, second=0, microsecond=0)
            cand = max(o, d)
            if cand + timedelta(minutes=minutes) <= c:
                return cand.astimezone(t.tzinfo)
    return None


def _ceil_minute(t: datetime) -> datetime:
    return t if (t.second == 0 and t.microsecond == 0) else (t.replace(second=0, microsecond=0) + timedelta(minutes=1))


def join_bonus(st: dict) -> timedelta:
    """Tempo extra do jogador (entre liberar o console e a imagem chegar): faz parte do intervalo bloqueado."""
    try:
        return timedelta(seconds=max(0, int(st.get('join_bonus_seconds', 15) or 0)))
    except (TypeError, ValueError):
        return timedelta(0)


def earliest_in_window(conn, console_id, a: datetime, b: datetime, minutes: int, setup: int, not_before: datetime,
                       exclude_reservation=None, extra: timedelta = timedelta(0)) -> datetime | None:
    bounds = conn.execute('select operating_starts_at, operating_ends_at from consoles where id=%s', (console_id,)).fetchone()
    if bounds and bounds['operating_starts_at']:
        a, b = max(a, bounds['operating_starts_at']), min(b, bounds['operating_ends_at'])
    d = timedelta(minutes=minutes)
    t = _ceil_minute(max(a, not_before))
    if d > b - t:
        return None
    busy = _busy(conn, console_id, t, b + timedelta(minutes=setup) + extra, exclude_reservation)
    hours = _hours(conn, console_id)
    return _first_free_start(t, b, minutes, setup, extra, hours, busy)


def _first_free_start(t, end, minutes, setup, extra, hours, busy):
    d = timedelta(minutes=minutes)
    block = timedelta(minutes=minutes + setup) + extra
    for _ in range(500):
        if d > end - t:
            return None
        if hours and not _within_hours(hours, t, t + d):
            nxt = _next_opening(hours, t, minutes)
            if nxt is None or nxt <= t:
                return None
            t = _ceil_minute(nxt)
            continue
        clash = next(((s, e) for s, e in busy if s < t + block and e > t), None)
        if clash is None:
            return t
        t = _ceil_minute(clash[1])
    return None


def _today_bounds(n: datetime, horizon: datetime) -> tuple[datetime, datetime]:
    """Início (00:00) e fim (00:00 do dia seguinte, limitado ao horizonte) do dia atual no fuso local."""
    local_n = timeutil.local(n)
    day_start = local_n.replace(hour=0, minute=0, second=0, microsecond=0)
    return day_start, min(day_start + timedelta(days=1), horizon)


def find_slots(conn, game_id, minutes: int, mode: str, start_at: datetime | None = None, console_id=None,
               lock: bool = False, exclude_reservation=None, consoles=None, target_date: date | None = None,
               daily: bool = False, today_only: bool = True) -> list[Slot]:
    """Retorna opções viáveis ordenadas (menor início, depois código do console) — regra transparente."""
    st = get_settings(conn)
    n = timeutil.now()
    setup = int(st['setup_minutes'])
    bonus = join_bonus(st)
    block = timedelta(minutes=minutes + setup) + bonus        # jogo + tempo extra + preparação do próximo
    horizon = n + timedelta(days=int(st['booking_horizon_days']))
    today_start, today_end = _today_bounds(n, horizon)
    restrict_day = daily or target_date is not None
    if restrict_day:
        local_n = timeutil.local(n)
        day_start = (today_start if target_date is None else
                     local_n.replace(year=target_date.year, month=target_date.month, day=target_date.day,
                                     hour=0, minute=0, second=0, microsecond=0))
        day_end = min(day_start + timedelta(days=1), horizon)
    if consoles is None:
        consoles = eligible_consoles(conn, game_id, console_id, lock=lock)
    if lock:
        agents = {agent_capacity.for_console(conn, row['id']) for row in consoles}
        for agent_id in sorted(agents - {None}):
            agent_capacity.lock_agent(conn, agent_id)
    out: list[Slot] = []
    for c in consoles:
        windows = conn.execute(
            """select id, starts_at, ends_at from console_game_assignments where console_id=%s and game_id=%s
               and status='active' and ends_at > %s and starts_at < %s order by starts_at""",
            (c['id'], game_id, n, horizon)).fetchall()
        for w in windows:
            if mode == 'scheduled':
                s = start_at
                # Cliente só marca horário fixo no dia atual; a remarcação pela equipe não tem esse limite.
                if s is None or (today_only and not fits_window(s, minutes, today_start, today_end)):
                    continue
                if not fits_window(s, minutes, w['starts_at'], w['ends_at']):
                    continue
                if c['operating_starts_at'] and not fits_window(s, minutes, c['operating_starts_at'], c['operating_ends_at']):
                    continue
                if s < n + timedelta(minutes=int(st['scheduled_lead_minutes'])):
                    continue
                busy = _busy(conn, c['id'], s, s + block, exclude_reservation)
                if any(bs < s + block and be > s for bs, be in busy):
                    continue
                if not _within_hours(_hours(conn, c['id']), s, s + timedelta(minutes=minutes)):
                    continue
            else:
                if restrict_day:
                    if day_end <= day_start:
                        continue
                    win_start = max(w['starts_at'], day_start)
                    win_end = min(w['ends_at'], day_end)
                    if win_end <= win_start:
                        continue
                    not_before = max(n + timedelta(minutes=int(st['queue_lead_minutes'])), day_start)
                else:
                    win_start, win_end = w['starts_at'], w['ends_at']
                    not_before = n + timedelta(minutes=int(st['queue_lead_minutes']))
                s = earliest_in_window(conn, c['id'], win_start, win_end, minutes, setup,
                                       not_before, exclude_reservation, bonus)
                if s is None:
                    continue
            out.append(Slot(str(c['id']), c['code'], c['name'], str(w['id']), w['starts_at'], w['ends_at'], s,
                            s + timedelta(minutes=minutes), s + block))
            break  # primeira janela viável deste console
    out.sort(key=lambda x: (x.start, x.console_code))
    return out


def max_scheduled_minutes(conn, game_id, start: datetime) -> int:
    """Maior duração contínua (min) para um horário fixo em `start`: até o fim da janela do jogo, o fim do período
    de operação do console ou a próxima reserva/bloqueio (descontando preparação e tempo extra).
    Cálculo direto (uma consulta por console); só consoles com faixas semanais de funcionamento caem na busca binária.
    """
    slots = find_slots(conn, game_id, 1, 'scheduled', start)
    if not slots:
        return 0
    st = get_settings(conn)
    n = timeutil.now()
    _, today_end = _today_bounds(n, n + timedelta(days=int(st['booking_horizon_days'])))
    gap = timedelta(minutes=int(st['setup_minutes'])) + join_bonus(st)
    best = 0
    for sl in slots:
        window_end = min(sl.window_end, today_end)
        if _hours(conn, sl.console_id):
            low, high = 1, int((window_end - start).total_seconds() // 60)
            while low < high:
                middle = (low + high + 1) // 2
                if find_slots(conn, game_id, middle, 'scheduled', start, console_id=sl.console_id):
                    low = middle
                else:
                    high = middle - 1
            best = max(best, low)
            continue
        end = window_end
        bounds = conn.execute('select operating_ends_at from consoles where id=%s', (sl.console_id,)).fetchone()
        if bounds and bounds['operating_ends_at']:
            end = min(end, bounds['operating_ends_at'])
        nxt = min((bs for bs, _ in _busy(conn, sl.console_id, start, end + gap) if bs >= start), default=None)
        if nxt is not None:
            end = min(end, nxt - gap)
        best = max(best, int((end - start).total_seconds() // 60))
    return max(0, best)


def _hm(dt: datetime) -> str:
    loc = timeutil.local(dt)
    today = timeutil.local(timeutil.now()).date()
    return loc.strftime('%H:%M') if loc.date() == today else loc.strftime('%d/%m às %H:%M')


def explain_unavailable(conn, game_id, minutes: int, mode: str, start_at: datetime | None,
                        target_date: date | None = None, daily: bool = False) -> str:
    """Motivo claro (e sugestão) quando o pacote não cabe — em vez de uma frase genérica."""
    st = get_settings(conn)
    n = timeutil.now()
    setup = int(st['setup_minutes'])
    consoles = eligible_consoles(conn, game_id)
    if not consoles:
        return 'Nenhum console está oferecendo este jogo no momento.'
    horizon = n + timedelta(days=int(st['booking_horizon_days']))
    today_start, today_end = _today_bounds(n, horizon)
    queue = find_slots(conn, game_id, minutes, 'queue', target_date=target_date,
                       daily=daily or mode == 'scheduled')
    first = f' Primeiro horário livre para {minutes} min: {_hm(queue[0].start)}.' if queue else ''
    if mode != 'scheduled' or start_at is None:
        if daily or target_date is not None:
            return 'Não há período livre suficiente para este pacote na data escolhida.' + (first or ' Tente uma duração menor ou outra data.')
        return ('Não há período livre suficiente para este pacote nas janelas em que o jogo está disponível.'
                + (first or ' Tente um pacote menor.'))
    lead = int(st['scheduled_lead_minutes'])
    if start_at < n + timedelta(minutes=lead):
        earliest = n + timedelta(minutes=lead)
        if earliest >= today_end:
            return 'Não há mais horário disponível para hoje (horário de Brasília).'
        return (f'O horário fixo precisa ser marcado com pelo menos {lead} minutos de antecedência: escolha a partir de '
                f'{_hm(_ceil_minute(earliest))}. Para jogar agora, use "Entrar na fila".')
    if start_at < today_start or start_at >= today_end:
        return 'Para horário fixo, escolha apenas horários do dia atual (horário de Brasília).'
    if start_at + timedelta(minutes=minutes) > today_end:
        return 'A reserva com horário fixo precisa terminar até o fim do dia atual (horário de Brasília).'
    reasons = []
    agent_full = False
    next_after = []
    for c in consoles:
        windows = conn.execute("""select starts_at, ends_at from console_game_assignments where console_id=%s and game_id=%s
                                  and status='active' and ends_at > %s order by starts_at""", (c['id'], game_id, n)).fetchall()
        inside = [w for w in windows if w['starts_at'] <= start_at < w['ends_at']]
        if not inside:
            nxt = next((w for w in windows if w['starts_at'] > start_at), None)
            reasons.append(f'o jogo só fica disponível a partir de {_hm(nxt["starts_at"])}' if nxt
                           else 'o jogo não está disponível nesse horário')
            continue
        w = inside[0]
        if start_at + timedelta(minutes=minutes) > w['ends_at']:
            reasons.append(f'o jogo fica disponível só até {_hm(w["ends_at"])} — o pacote de {minutes} min precisa terminar até lá')
            continue
        if not _within_hours(_hours(conn, c['id']), start_at, start_at + timedelta(minutes=minutes)):
            reasons.append('o horário está fora do funcionamento do console')
            continue
        end = start_at + timedelta(minutes=minutes + setup) + join_bonus(st)
        if any(a < end and b > start_at for a, b in agent_capacity.runtime_busy(conn, c['id'], start_at, end)):
            agent_full = True
        free = earliest_in_window(conn, c['id'], start_at, w['ends_at'], minutes, setup, start_at)
        if free is not None:
            next_after.append(free)
        for later in windows:
            if later['starts_at'] > start_at:
                found = earliest_in_window(conn, c['id'], later['starts_at'], later['ends_at'], minutes, setup, later['starts_at'])
                if found is not None:
                    next_after.append(found)
        reasons.append(f'já existe outra reserva nesse horário (com {setup} min de preparação entre jogadores)'
                       + (f'; próximo horário livre: {_hm(free)}' if free else ''))
    if agent_full:
        return 'Horário cheio.' + (f' Próximo horário disponível: {_hm(min(next_after))}.' if next_after else '')
    msg = reasons[0] if reasons else 'o horário não está livre'
    return msg[0].upper() + msg[1:] + '.'


# ------------------------------------------------------------------ preços
def _console_rate(conn, console_id):
    return conn.execute('''
        select c.owner_user_id, r.min_minutes, r.max_minutes, r.rate_unit, r.rate_cents, r.paused
        from consoles c left join owner_console_rates r on r.console_id=c.id where c.id=%s
    ''', (console_id,)).fetchone()


def _owner_package(game, rate, minutes):
    if (rate['paused'] or rate['min_minutes'] is None
            or not rate['min_minutes'] <= minutes <= rate['max_minutes']
            or not game['min_minutes'] <= minutes <= game['max_minutes']):
        return None
    divisor = 60 if rate['rate_unit'] == 'hour' else 1
    return {'id': None, 'price_cents': max(1, (rate['rate_cents'] * minutes + divisor // 2) // divisor)}


def resolve_package(conn, game: dict, console_id, platform_id, minutes: int, at: datetime, *, check_rate: bool = True) -> dict | None:
    if minutes < MINIMUM_BOOKING_MINUTES:
        return None
    if check_rate:
        rate = _console_rate(conn, console_id)
        if rate and rate['owner_user_id'] is not None:
            return _owner_package(game, rate, minutes)
    per_minute = get_settings(conn)['booking_rate_cents_per_minute']
    if per_minute > 0:
        price = per_minute * minutes
        return {'id': None, 'price_cents': price} if 0 < price <= MAX_PRICE_CENTS else None
    if not game['min_minutes'] <= minutes <= game['max_minutes']:
        return None
    lt = timeutil.local(at).time()
    rows = conn.execute(
        """select * from price_packages where active and minutes=%s
             and (game_id is null or game_id=%s) and (console_id is null or console_id=%s)
             and (platform_id is null or platform_id=%s)
             and (valid_from is null or valid_from <= %s) and (valid_until is null or valid_until > %s)
             and (local_start_time is null or (%s >= local_start_time and %s < local_end_time))
           order by ((game_id is not null)::int*4 + (console_id is not null)::int*2 + (platform_id is not null)::int) desc,
                    price_cents asc limit 1""",
        (minutes, game['id'], console_id, platform_id, at, at, lt, lt)).fetchone()
    return rows


def offered_minutes(conn, game: dict, consoles: list[dict] | None = None) -> list[dict]:
    """Pacotes oferecidos (a partir de), calculados no servidor."""
    n = timeutil.now()
    rows = conn.execute(
        """select minutes, min(price_cents) price_cents, bool_or(is_promotion) promo from price_packages
           where active and (game_id is null or game_id=%s) and minutes between %s and %s
             and (valid_from is null or valid_from <= %s) and (valid_until is null or valid_until > %s)
           group by minutes order by minutes""",
        (game['id'], max(MINIMUM_BOOKING_MINUTES, game['min_minutes']), game['max_minutes'], n, n)).fetchall()
    if consoles is None:
        consoles = eligible_consoles(conn, game['id'])
    owner_rates = conn.execute('''
        select min_minutes, max_minutes, rate_unit, rate_cents from owner_console_rates
        where not paused and console_id=any(%s)
    ''', ([console['id'] for console in consoles],)).fetchall() if consoles else []
    return _merge_offers(game, rows, owner_rates)


def _merge_offers(game: dict, packages: list[dict], owner_rates: list[dict]) -> list[dict]:
    """Junta os pacotes (um por duração) com as tarifas dos proprietários, ficando o menor preço."""
    offers = {r['minutes']: dict(r) for r in packages}
    for rate in owner_rates:
        low = max(MINIMUM_BOOKING_MINUTES, game['min_minutes'], rate['min_minutes'])
        high = min(game['max_minutes'], rate['max_minutes'], 480)
        if low > high:
            continue
        choices = {low, high, *range((low + 4) // 5 * 5, high + 1, 5)}
        divisor = 60 if rate['rate_unit'] == 'hour' else 1
        for minutes in choices:
            price = max(1, (rate['rate_cents'] * minutes + divisor // 2) // divisor)
            offer = offers.get(minutes)
            if offer is None or price < offer['price_cents']:
                offers[minutes] = {'minutes': minutes, 'price_cents': price, 'promo': False}
    return [offers[minutes] for minutes in sorted(offers)]


def platform_cut(price: int, owner_share_bps: int) -> int:
    """O que sobra para a plataforma depois da parte do proprietário sobre o preço cheio."""
    return price - (price * owner_share_bps + 5000) // 10000


def highest_offer_cents(conn, games: list[dict], lowest: int) -> int | None:
    """Maior preço ofertado (>= lowest minutos) entre os jogos: o mesmo de offered_minutes jogo a jogo,
    mas com um número fixo de consultas (cada ida ao banco custa dezenas de ms)."""
    n = timeutil.now()
    packages = conn.execute(
        """select game_id, minutes, price_cents from price_packages
           where active and (valid_from is null or valid_from <= %s) and (valid_until is null or valid_until > %s)""",
        (n, n)).fetchall()
    rates = conn.execute('select console_id, min_minutes, max_minutes, rate_unit, rate_cents '
                         'from owner_console_rates where not paused').fetchall()
    rates_by_game: dict = {}
    consoles = eligible_consoles(conn, None) if rates else []
    if consoles:
        links = conn.execute(f"""select distinct a.game_id, a.console_id from console_game_assignments a
            where a.console_id=any(%s) and a.status='active' and a.ends_at > %s and {game_offerings.recognized_sql()}""",
            ([c['id'] for c in consoles], n)).fetchall()
        for link in links:
            rates_by_game.setdefault(link['game_id'], []).extend(
                rate for rate in rates if rate['console_id'] == link['console_id'])
    highest = None
    for game in games:
        low, high = max(MINIMUM_BOOKING_MINUTES, game['min_minutes']), game['max_minutes']
        cheapest: dict = {}
        for p in packages:
            if p['game_id'] in (None, game['id']) and low <= p['minutes'] <= high:
                if p['minutes'] not in cheapest or p['price_cents'] < cheapest[p['minutes']]['price_cents']:
                    cheapest[p['minutes']] = p
        for offer in _merge_offers(game, list(cheapest.values()), rates_by_game.get(game['id'], [])):
            if offer['minutes'] >= lowest and (highest is None or offer['price_cents'] > highest):
                highest = offer['price_cents']
    return highest


def check_new_coupon(conn, discount_type: str, value: int, game_id, min_minutes: int | None,
                     commission_bps: int = 0) -> None:
    """Recusa na criação o cupom que ultrapassa a parte da plataforma (a aplicação confere o preço real)."""
    st = get_settings(conn)
    share = int(st['owner_share_bps']) + commission_bps     # card 499: a comissão também sai da plataforma
    if discount_type == 'percent':
        if value * 100 > 10000 - share:
            raise unprocessable('invalid_coupon', 'O desconto não pode ser maior que a parte da plataforma: '
                                f'no máximo {max(0, 10000 - share) // 100}%.')
        return
    if discount_type != 'fixed':
        return
    games = conn.execute('select id, min_minutes, max_minutes from games where %s::uuid is null or id=%s',
                         (game_id, game_id)).fetchall()
    lowest = max(MINIMUM_BOOKING_MINUTES, min_minutes or 0)
    per_minute = int(st['booking_rate_cents_per_minute'])
    offered = highest_offer_cents(conn, games, lowest)
    prices = [] if offered is None else [offered]
    prices += [per_minute * game['max_minutes'] for game in games if per_minute and game['max_minutes'] >= lowest]
    # Sem preço cadastrado não há o que comparar.
    if prices and value > platform_cut(max(prices), share):
        raise unprocessable('invalid_coupon', 'O desconto não pode ser maior que a parte da plataforma: '
                            f'no máximo {timeutil.money(platform_cut(max(prices), share))}.')


def coupon_state(coupon: dict, taken: int, now: datetime) -> str:
    """Estado informado no admin, pelas mesmas condições com que apply_coupon recusa o cupom.
    `taken` = reservas que ocupam o limite total (usadas ou aguardando pagamento)."""
    if not coupon['active']:
        return 'disabled'
    if coupon['valid_until'] and coupon['valid_until'] <= now:
        return 'expired'
    if coupon['max_redemptions'] is not None and taken >= coupon['max_redemptions']:
        return 'exhausted'
    if coupon['valid_from'] and coupon['valid_from'] > now:
        return 'scheduled'
    return 'active'


OWN_CONSOLE_COUPON = 'Este cupom não vale neste console. Remova o cupom ou escolha outro console.'


def _coupon_streamer(conn, code: str) -> dict | None:
    """Streamer de um cupom de parceria ativo, para a escolha do console pular os dele. Sem trava:
    apply_coupon confere de novo, já com o cupom e o streamer travados."""
    return conn.execute('''select s.user_id, s.owner_user_id, s.email, s.destination_enc
                           from coupons c join streamers s on s.id=c.streamer_id
                           where c.code=%s and c.active and s.status='active' ''', (code.strip().upper(),)).fetchone()


def apply_coupon(conn, code: str | None, user_id, game_id, minutes: int, price: int,
                 owner_share_bps: int | None = None, owner_user_id=None) -> tuple[dict | None, int]:
    if not code:
        return None, 0
    n = timeutil.now()
    c = conn.execute('select * from coupons where code=%s for update', (code.strip().upper(),)).fetchone()
    if not c or not c['active'] or (c['valid_from'] and c['valid_from'] > n) or (c['valid_until'] and c['valid_until'] <= n):
        raise unprocessable('invalid_coupon', 'Cupom inválido ou expirado.')
    if c['game_id'] and str(c['game_id']) != str(game_id):
        raise unprocessable('invalid_coupon', 'Cupom não é válido para este jogo.')
    if c['min_minutes'] and minutes < c['min_minutes']:
        raise unprocessable('invalid_coupon', f"Cupom exige pacote de pelo menos {c['min_minutes']} minutos.")
    used = conn.execute("select count(*) n from coupon_redemptions where coupon_id=%s and status<>'released'", (c['id'],)).fetchone()['n']
    mine = conn.execute("select count(*) n from coupon_redemptions where coupon_id=%s and user_id=%s and status<>'released'", (c['id'], user_id)).fetchone()['n']
    if c['max_redemptions'] is not None and used >= c['max_redemptions']:
        raise unprocessable('invalid_coupon', 'Cupom esgotado.')
    if mine >= c['per_user_limit']:
        raise unprocessable('invalid_coupon', 'Você já utilizou este cupom.')
    commission_bps = 0
    if c.get('streamer_id'):
        streamer = conn.execute('''select status, commission_bps, user_id, owner_user_id, email, destination_enc
                                   from streamers where id=%s for share''', (c['streamer_id'],)).fetchone()
        if streamer['status'] != 'active':
            raise unprocessable('invalid_coupon', 'Cupom inválido ou expirado.')
        from .streamers import owns_console
        if owns_console(conn, streamer, owner_user_id):
            raise unprocessable('invalid_coupon', OWN_CONSOLE_COUPON, subcode='own_console')
        commission_bps = streamer['commission_bps']
        c = {**c, 'streamer_share_bps': commission_bps, 'streamer_user_id': streamer['user_id']}
    disc = price * c['discount_value'] // 100 if c['discount_type'] == 'percent' else c['discount_value']
    disc = min(price, disc)
    if owner_share_bps is not None or c.get('streamer_id'):
        cut = platform_cut(price, owner_share_bps or 0) - (price * commission_bps + 5000) // 10000
        if disc > cut:
            raise unprocessable('invalid_coupon', 'Cupom não pode ser usado neste pacote: o desconto é maior que a parte da '
                                f'plataforma (máximo de {timeutil.money(max(0, cut))}).')
    return c, disc


# ------------------------------------------------------------------ reservas
def _code() -> str:
    return 'LP-' + ''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(6))


def create_reservation(user, game_id, minutes: int, mode: str, start_at: datetime | None, coupon_code: str | None,
                       accept_policy: bool, console_id=None, ip: str | None = None, conn=None,
                       target_date: date | None = None, stripe_tokens=None, player_count=1,
                       multiplayer_refs=None) -> dict:
    validate_booking_minutes(minutes)
    if type(player_count) is not int or player_count not in (1, 2):
        raise unprocessable('validation_error', 'Número de jogadores inválido.')
    if player_count == 2:
        from . import multiplayer
        multiplayer.require_access(conn, user.user_id)
    owner_terms.lock(conn)
    if mode not in ('queue', 'scheduled'):
        raise unprocessable('validation_error', 'Modo de reserva inválido.')
    if mode == 'scheduled':
        if start_at is None or start_at.tzinfo is None:
            raise unprocessable('validation_error', 'Informe data e hora com fuso horário.')
        if start_at.second or start_at.microsecond:
            raise unprocessable('validation_error', 'O horário deve estar em minutos exatos.')
    if not accept_policy:
        raise unprocessable('policy_required', 'É necessário aceitar a política de agendamento, ausência e cancelamento.')
    current = maintenance.require_booking_open(conn)
    st = get_settings(conn)
    if mode == 'queue' and not st['queue_mode_enabled']:
        raise AppError(409, 'feature_disabled', 'A compra em modo fila está desativada no momento.')
    if mode == 'scheduled' and not st['scheduled_mode_enabled']:
        raise AppError(409, 'feature_disabled', 'A compra com horário marcado está desativada no momento.')
    if coupon_code and not st['coupons_enabled']:
        raise AppError(409, 'feature_disabled', 'O uso de cupons está desativado no momento.')
    if st['sales_paused']:
        raise AppError(409, 'sales_paused', 'Vendas pausadas temporariamente. ' + (st.get('sales_paused_reason') or ''))
    if current['state'] == 'scheduled' and mode == 'scheduled':
        blocked_until = start_at + timedelta(minutes=minutes + int(st['setup_minutes'])) + join_bonus(st)
        if maintenance.intersects(maintenance.booking_block(conn), start_at, blocked_until):
            raise conflict('maintenance_window', 'O horário solicitado coincide com a manutenção programada.')
    game = conn.execute('select * from games where id=%s', (game_id,)).fetchone()
    game_sellable(conn, game)
    n = timeutil.now()
    # Serializa os limites por jogador antes das travas de reservas e consoles.
    conn.execute('select id from users where id=%s for no key update', (user.user_id,))
    # Reserva provisória abandonada do MESMO jogo (o jogador voltou e reservou de novo): libera o horário antigo para
    # não empilhar holds na fila. Não toca em reservas com pagamento em andamento (Pix gerado, cartão em análise).
    abandoned = conn.execute(
        """select * from reservations r where r.user_id=%s and r.game_id=%s and r.status='pending_payment' and r.hold_expires_at > %s
             and not exists (select 1 from payments p where p.reservation_id=r.id and p.status in ('created','pending','approved'))
           for update""", (user.user_id, game_id, n)).fetchall()
    candidates = eligible_consoles(conn, game_id, console_id)
    console_ids = {row['id'] for row in candidates} | {old['console_id'] for old in abandoned}
    lock_consoles_for_capacity(conn, console_ids)
    game_offerings.lock_recognition(conn, console_ids)
    candidates = [row for row in eligible_consoles(conn, game_id, console_id) if row['id'] in console_ids]
    if player_count == 2:
        from .consoles import console_ref
        approved = []
        for row in candidates:
            ref = (multiplayer_refs or {}).get(str(row['id']))
            if not ref or ref != console_ref(conn, row['id']):
                continue
            if not mel0049_gate.storage_present(conn) or mel0049_gate.gate_for_operation(conn, row['id']) is None:
                continue
            try:
                multiplayer.prepare_guest_context(conn, {'player_count': 2, 'user_id': user.user_id,
                    'game_id': game_id, 'console_id': row['id']}, ref)
            except AppError:
                continue
            approved.append(row)
        candidates = approved
    from app.services import stripe_readiness
    tokens = stripe_tokens or {}
    candidates = [row for row in candidates if stripe_readiness.booking_ready(
        conn, row['owner_user_id'], tokens.get(str(row['owner_user_id'])))]
    for old in abandoned:
        release_reservation(conn, old, 'cancelled', 'Substituída por uma nova reserva do mesmo jogo.', user.user_id)
    pend = conn.execute("select count(*) n from reservations where user_id=%s and status='pending_payment' and hold_expires_at > %s",
                        (user.user_id, n)).fetchone()['n']
    if pend >= int(st['max_pending_holds_per_user']):
        raise conflict('too_many_holds', 'Você já tem reservas aguardando pagamento. Conclua ou cancele antes de criar outra.')
    fut = conn.execute("""select count(*) n from reservations where user_id=%s
                          and ((status in ('confirmed','active') and ends_at > %s)
                               or (status='pending_payment' and hold_expires_at > %s))""",
                       (user.user_id, n, n)).fetchone()['n']
    if fut >= int(st['max_future_reservations_per_user']):
        raise conflict('too_many_reservations', 'Limite de reservas futuras atingido.')
    if not st['booking_rate_cents_per_minute'] and minutes not in {offer['minutes'] for offer in offered_minutes(conn, game)}:
        raise unprocessable('invalid_package', 'Pacote de tempo indisponível para este jogo.')
    # Expira holds vencidos e trava os consoles candidatos (serializa reservas concorrentes por console).
    expire_stale_holds(conn)
    slots = find_slots(conn, game['id'], minutes, mode, start_at, console_id, consoles=candidates,
                       target_date=target_date, daily=(mode == 'queue'))
    chosen, pkg, inventory = None, None, None
    streamer, own_skipped = _coupon_streamer(conn, coupon_code) if coupon_code else None, False
    if streamer:
        from .streamers import owns_console
    for s in slots:
        inventory = conn.execute('select platform_id, owner_user_id from consoles where id=%s', (s.console_id,)).fetchone()
        if streamer and owns_console(conn, streamer, inventory['owner_user_id']):
            own_skipped = True          # cupom de parceria: procura outro console livre antes de recusar
            continue
        pkg = resolve_package(conn, game, s.console_id, inventory['platform_id'], minutes, s.start)
        if pkg and runtime_slot_available(conn, s.console_id, s.start, s.blocked_until):
            if player_count == 2:
                pkg = {**pkg, 'price_cents': pkg['price_cents'] * 2}
            chosen = s
            break
    if not chosen:
        if own_skipped:
            raise unprocessable('invalid_coupon', OWN_CONSOLE_COUPON, subcode='own_console')
        raise conflict('slot_unavailable' if mode == 'scheduled' else 'no_availability',
                       explain_unavailable(conn, game['id'], minutes, mode, start_at,
                                           target_date=target_date, daily=(mode == 'queue')))
    coupon, discount = apply_coupon(conn, coupon_code, user.user_id, game['id'], minutes, pkg['price_cents'],
                                    st['owner_share_bps'] if inventory['owner_user_id'] else None,
                                    inventory['owner_user_id'])
    try:
        with conn.transaction():
            owner_terms.require_sale_acceptance(conn, inventory['owner_user_id'])
            r = insert(conn, 'reservations', {
                'code': _code(), 'user_id': user.user_id, 'game_id': game['id'], 'console_id': chosen.console_id,
                'assignment_id': chosen.assignment_id, 'package_id': pkg['id'], 'coupon_id': coupon['id'] if coupon else None,
                'owner_user_id': inventory['owner_user_id'],
                'player_count': player_count,
                'owner_share_bps': st['owner_share_bps'] if inventory['owner_user_id'] else None,
                **payout_deadline.sale_snapshot(conn, inventory['owner_user_id'], coupon.get('streamer_user_id') if coupon else None),
                'mode': mode, 'minutes': minutes, 'setup_minutes': int(st['setup_minutes']),
                'starts_at': chosen.start, 'ends_at': chosen.end, 'blocked_until': chosen.blocked_until,
                'status': 'pending_payment', 'price_cents': pkg['price_cents'], 'discount_cents': discount,
                'total_cents': pkg['price_cents'] - discount, 'hold_expires_at': n + timedelta(minutes=int(st['hold_minutes']))})
    except psycopg.errors.ExclusionViolation:
        raise conflict('slot_taken', 'Outro jogador acabou de reservar este horário. Tente novamente.')
    except psycopg.errors.CheckViolation as error:
        if error.diag.constraint_name == 'owner_terms_v21_acceptance':
            raise conflict('owner_terms_required', 'Proprietário com aceite pendente. Escolha outro console.')
        raise
    insert(conn, 'reservation_holds', {'reservation_id': r['id'], 'expires_at': r['hold_expires_at']})
    if coupon:
        insert(conn, 'coupon_redemptions', {'coupon_id': coupon['id'], 'user_id': user.user_id, 'reservation_id': r['id'],
                                            'discount_cents': discount, 'streamer_id': coupon.get('streamer_id'),
                                            'streamer_share_bps': coupon.get('streamer_share_bps')})
    cancel_doc = conn.execute("select id, version, title, body from policy_documents where kind='cancellation' and is_current").fetchone()
    if cancel_doc:
        legal.record_acceptance(conn, user.user_id, cancel_doc, 'checkout', ip, reservation_id=r['id'])
    audit_event(conn, 'reservation.hold_created', 'reservations', r['id'],
                details={'mode': mode, 'minutes': minutes, 'console': chosen.console_code})
    return r


def runtime_slot_available(conn, console_id, starts, ends, *, exclude=None):
    try:
        agent_capacity.require_runtime_slot(conn, console_id, starts, ends, exclude=exclude)
    except AppError as error:
        if error.code != 'agent_runtime_capacity':
            raise
        audit_event(conn, 'agent.capacity_rejected', 'console_agents', error.extra['agent_id'], details=error.extra)
        return False
    return True


def push_queue_after(conn, r: dict, needed_until, *, retry_on_contention=False):
    """Abre espaço até `needed_until` empurrando as próximas reservas EM FILA do console (em cadeia).

    Retorna None se conseguiu (ou nada atrapalhava) ou o limite possível: início da primeira reserva que não pode
    mudar (horário marcado ou já com sessão). Horários marcados nunca são movidos.
    """
    rows = conn.execute('''select r.*, g.title, exists(select 1 from game_sessions s where s.reservation_id=r.id) has_session,
                          a.ends_at window_end, c.operating_ends_at
                   from reservations r join games g on g.id=r.game_id join consoles c on c.id=r.console_id
                   left join console_game_assignments a on a.id=r.assignment_id
                   where r.console_id in (select public.physical_console_ids(%s)) and r.id<>%s and r.status = any(%s) and r.starts_at >= %s
                   order by r.starts_at''',
                        (r['console_id'], r['id'], list(OCCUPYING), r['blocked_until'])).fetchall()
    window = maintenance.booking_block(conn)
    if maintenance.intersects(window, r['starts_at'], needed_until):
        return max(r['blocked_until'], window[0])
    cursor, moves = needed_until, []
    for x in rows:
        if x['starts_at'] >= cursor:
            break                                       # há folga: a cadeia termina aqui
        delta = cursor - x['starts_at']
        # Não move: horário marcado, já em sessão, ou o novo horário sairia da janela do jogo / operação do console.
        limit = min((t for t in (x['window_end'], x['operating_ends_at']) if t is not None), default=None)
        enters_maintenance = maintenance.intersects(window, x['starts_at'] + delta, x['blocked_until'] + delta)
        if x['console_id'] != r['console_id'] or enters_maintenance or x['mode'] != 'queue' or x['has_session'] or (limit is not None and x['ends_at'] + delta > limit):
            return x['starts_at'] if not moves else moves[0][0]['starts_at']
        moves.append((x, delta))
        cursor = x['blocked_until'] + delta
    if not runtime_slot_available(conn, r['console_id'], r['starts_at'], needed_until, exclude=r['id']):
        return r['blocked_until']
    for x, delta in moves:
        if not runtime_slot_available(conn, x['console_id'], x['starts_at'] + delta,
                                       x['blocked_until'] + delta, exclude=x['id']):
            return r['blocked_until']
    try:
        with conn.transaction():
            for x, _ in moves:
                current = conn.execute('''select starts_at, ends_at, blocked_until, status from reservations
                                          where id=%s for update nowait''', (x['id'],)).fetchone()
                if not current or any(current[key] != x[key] for key in current):
                    raise psycopg.errors.LockNotAvailable('A fila mudou durante o ajuste.')
    except psycopg.errors.LockNotAvailable:
        if retry_on_contention:
            raise
        return r['blocked_until']
    for x, delta in reversed(moves):                   # do último para o primeiro: nunca sobrepõe no meio
        conn.execute('update reservations set starts_at=%s, ends_at=%s, blocked_until=%s where id=%s',
                     (x['starts_at'] + delta, x['ends_at'] + delta, x['blocked_until'] + delta, x['id']))
        notifications.notify(conn, str(x['user_id']), 'queue_changed',
                             {'jogo': x['title'], 'inicio_previsto': timeutil.fmt_time(x['starts_at'] + delta),
                              'mensagem': 'Sua vez foi adiada um pouco porque o jogador anterior começou mais tarde.'},
                             dedupe=f"queue_changed:{x['id']}:{int((x['starts_at'] + delta).timestamp())}", link=f"/sessoes/{x['id']}")
    return None


def _start_at_payment(conn, r: dict, n) -> None:
    """Fila paga depois do horário estimado: a vez começa no pagamento (o checkout não consome o tempo do jogador)."""
    if r['mode'] != 'queue' or r['starts_at'] >= n:
        return
    delta = n - r['starts_at']
    cap = push_queue_after(conn, r, r['blocked_until'] + delta, retry_on_contention=True)
    if cap is not None:
        delta = max(timedelta(0), min(delta, cap - r['blocked_until']))
    if delta > timedelta(0):
        conn.execute('update reservations set starts_at=%s, ends_at=%s, blocked_until=%s where id=%s',
                     (r['starts_at'] + delta, r['ends_at'] + delta, r['blocked_until'] + delta, r['id']))


def physical_slot_available(conn, reservation_id) -> bool:
    """Trava o hardware e arbitra conflitos legados no banco até o commit."""
    return conn.execute('select public.physical_reservation_available(%s) available',
                        (reservation_id,)).fetchone()['available']


def require_direct_connection(conn, r, user_id, proof, client_ip) -> None:
    """Card 422: com o teto do relé curto, o checkout só aceita quem provou conectar direto."""
    from . import direct_test
    direct_test.require_for_checkout(conn, r, user_id, proof, client_ip)


def confirm_reservation(conn, reservation_id, source: str, approved_at=None) -> str:
    """Chamado pelo processamento de pagamento aprovado. Retorna o estado final.
    Pagamento tardio: se o hold expirou e o horário ainda está livre, reconfirma; se não, NÃO fura a fila:
    vai para needs_resolution (remarcação/reembolso)."""
    n = timeutil.now()
    r = conn.execute('select * from reservations where id=%s for update', (reservation_id,)).fetchone()
    if r.get('multiplayer_resolution_required'):
        conn.execute("update reservations set status='needs_resolution' where id=%s and status in ('pending_payment','expired','needs_resolution')", (r['id'],))
        audit_event(conn, 'reservation.multiplayer_late_payment', 'reservations', r['id'], details={'source': source})
        return 'needs_resolution'
    if r['status'] in ('confirmed', 'active', 'completed'):
        return r['status']
    conn.execute('select id from consoles where id=%s for update', (r['console_id'],))
    if r.get('player_count', 1) == 2:
        capable = conn.execute("""select 1 from consoles c join psn_accounts b on b.id=c.guest_psn_account_id
            where c.id=%s and (c.multiplayer_sale_enabled or c.multiplayer_primary_suspended)
              and b.multiplayer_guest and b.status='linked' and b.account_id is not null
              and b.credentials_enc is null and b.owner_user_id is not distinct from c.owner_user_id
              and not exists(select 1 from psapp_links l where l.psn_account_id=b.id and (l.state='active' or l.cleanup_pending))""", (r['console_id'],)).fetchone()
        if not capable:
            conn.execute("""update reservations set status='needs_resolution',multiplayer_resolution_required=true,
                resolution_notes='Conta multiplayer indisponível. Solicite o estorno integral.' where id=%s""", (r['id'],))
            audit_event(conn, 'reservation.multiplayer_late_payment', 'reservations', r['id'], details={'source': source})
            return 'needs_resolution'
    physically_available = physical_slot_available(conn, r['id'])
    paid_at = min(approved_at, n) if approved_at else n     # aprovação no provedor (aviso pode atrasar)
    overlaps_maintenance = maintenance.intersects(
        maintenance.booking_block(conn), r['starts_at'], r['blocked_until'])
    if (physically_available and r['status'] == 'pending_payment'
            and r['hold_expires_at'] > paid_at and not overlaps_maintenance):
        try:
            with conn.transaction():
                _start_at_payment(conn, r, paid_at)
                conn.execute("update reservations set status='confirmed', confirmed_at=%s, hold_expires_at=null where id=%s", (n, r['id']))
                conn.execute("update reservation_holds set released_at=%s, release_reason='paid' where reservation_id=%s and released_at is null", (n, r['id']))
                conn.execute("update coupon_redemptions set status='redeemed' where reservation_id=%s", (r['id'],))
                recompute_queue(conn, r['console_id'])
                return 'confirmed'
        except psycopg.errors.ExclusionViolation:
            physically_available = False
    if physically_available and r['status'] in ('pending_payment', 'expired'):
        still_ok = not overlaps_maintenance and r['starts_at'] > n and not any(
            bs < r['blocked_until'] and be > r['starts_at'] for bs, be in _busy(conn, r['console_id'], r['starts_at'], r['blocked_until'], r['id']))
        a = conn.execute("select * from console_game_assignments where id=%s and status='active'", (r['assignment_id'],)).fetchone()
        if (still_ok and a and fits_window(r['starts_at'], r['minutes'], a['starts_at'], a['ends_at'])
                and runtime_slot_available(conn, r['console_id'], r['starts_at'], r['blocked_until'], exclude=r['id'])):
            try:
                with conn.transaction():
                    conn.execute("update reservations set status='confirmed', confirmed_at=%s, hold_expires_at=null where id=%s", (n, r['id']))
                conn.execute("update reservation_holds set release_reason='late_payment_reconfirmed' where reservation_id=%s", (r['id'],))
                conn.execute("update coupon_redemptions set status='redeemed' where reservation_id=%s", (r['id'],))
                audit_event(conn, 'reservation.late_payment_reconfirmed', 'reservations', r['id'], details={'source': source})
                recompute_queue(conn, r['console_id'])
                return 'confirmed'
            except psycopg.errors.ExclusionViolation:
                pass
    conn.execute("""update reservations set status='needs_resolution',
                    resolution_notes='Pagamento aprovado após expiração/cancelamento; horário indisponível. Reembolso ou remarcação necessários.'
                    where id=%s""", (r['id'],))
    audit_event(conn, 'reservation.needs_resolution', 'reservations', r['id'], details={'source': source, 'previous': r['status']})
    notifications.notify(conn, str(r['user_id']), 'needs_resolution', {'codigo': r['code']},
                         dedupe=f"needs_resolution:{r['id']}", link='/sessoes')
    return 'needs_resolution'


def _queue_members(conn, console_id, n) -> list[dict]:
    rows = conn.execute(
        """select r.id, r.user_id, r.game_id, r.starts_at, r.ends_at, r.minutes, u.username,
                  s.status='active' and s.contract_starts_at <= %s and s.contract_ends_at > %s as playing
           from reservations r join users u on u.id=r.user_id
           left join game_sessions s on s.reservation_id=r.id
           where r.console_id=%s and r.status in ('confirmed','active') and r.ends_at > %s
           order by r.starts_at, r.id""",
        (n, n, console_id, n)).fetchall()
    playing_seen = False
    for i, r in enumerate(rows, start=1):
        r['position'] = i
        r['status'] = 'playing' if r['playing'] else 'next' if i == 1 or (i == 2 and playing_seen) else 'waiting'
        playing_seen = playing_seen or bool(r['playing'])
    return rows


def queue_rows(conn, console_id) -> list[dict]:
    """Fila atual com user_id (para marcar "sou eu" por pedido). Não expor as linhas na resposta."""
    return _queue_members(conn, console_id, timeutil.now())


QUEUE_CACHE_SECONDS = 5
_queue_generation: dict[str, int] = {}


def cached_queue_rows(console_id) -> list[dict]:
    """Card 539: fila do console igual para todos, para a tela "Minhas filas". Somente leitura: quem chama marca o
    "sou eu" por pedido, não altera as linhas e não expõe user_id. Regras de fila e reserva leem o banco."""
    key = ('queue', str(console_id), _queue_generation.get(str(console_id), 0))
    return public_cache.cached(key, lambda: fresh_queue_rows(console_id), 'live', QUEUE_CACHE_SECONDS)


def fresh_queue_rows(console_id) -> list[dict]:
    with get_pool().connection() as conn:
        return queue_rows(conn, console_id)


def _queue_changed(conn, console_id) -> None:
    def bump():
        _queue_generation[str(console_id)] = _queue_generation.get(str(console_id), 0) + 1

    try:
        after_commit(conn, bump)
    except RuntimeError:  # conexão fora de tx(): descartar antes do commit só custa uma releitura
        bump()


def recompute_queue(conn, console_id) -> None:
    """Atualiza os registros persistidos com a posição real das reservas em aberto."""
    rows = _queue_members(conn, console_id, timeutil.now())
    changed = 0
    for r in rows:
        changed += conn.execute(
            """insert into queue_entries(reservation_id, console_id, user_id, position, status, estimated_start_at, estimated_end_at)
               values (%s,%s,%s,%s,%s,%s,%s)
               on conflict (reservation_id) do update set position=excluded.position, status=excluded.status,
                 estimated_start_at=excluded.estimated_start_at, estimated_end_at=excluded.estimated_end_at
               where queue_entries.position is distinct from excluded.position or queue_entries.status is distinct from excluded.status
                 or queue_entries.estimated_start_at is distinct from excluded.estimated_start_at
                 or queue_entries.estimated_end_at is distinct from excluded.estimated_end_at""",
            (r['id'], console_id, r['user_id'], r['position'], r['status'], r['starts_at'], r['ends_at'])).rowcount
    changed += conn.execute("""update queue_entries q set status=case when r.status='completed' then 'done' else 'left' end
                    from reservations r where r.id=q.reservation_id and q.console_id=%s
                      and q.status in ('waiting','next','playing') and not (q.reservation_id = any(%s))""",
                 (console_id, [r['id'] for r in rows])).rowcount
    if changed:  # o worker recalcula tudo periodicamente: só descarta o cache quando a fila mudou
        _queue_changed(conn, console_id)


def compact_queue(conn, console_id) -> int:
    """Quando um intervalo é liberado (cancelamento, término antecipado, no-show), reservas em MODO FILA
    podem ser antecipadas (nunca atrasadas). Horários fixos não mudam. Usuário é avisado."""
    conn.execute('select id from consoles where id=%s for update', (console_id,))
    st = get_settings(conn)
    n = timeutil.now()
    lead = n + timedelta(minutes=max(int(st['queue_lead_minutes']), 5))
    moved = 0
    rows = conn.execute(
        """select r.*, a.starts_at a_start, a.ends_at a_end, g.title from reservations r
           join console_game_assignments a on a.id=r.assignment_id join games g on g.id=r.game_id
           where r.console_id=%s and r.mode='queue' and r.status='confirmed' and r.starts_at > %s order by r.starts_at for update of r""",
        (console_id, lead)).fetchall()
    for r in rows:
        # Mantém o intervalo bloqueado da própria reserva (inclui o tempo extra do jogador definido ao reservar).
        extra = max(timedelta(0), (r['blocked_until'] - r['starts_at']) - timedelta(minutes=r['minutes'] + r['setup_minutes']))
        s = earliest_in_window(conn, console_id, r['a_start'], r['a_end'], r['minutes'], r['setup_minutes'], lead, r['id'], extra)
        if s is None or s >= r['starts_at'] - timedelta(minutes=1):
            continue
        if not runtime_slot_available(conn, console_id, s, s + (r['blocked_until'] - r['starts_at']), exclude=r['id']):
            continue
        conn.execute('update reservations set starts_at=%s, ends_at=%s, blocked_until=%s where id=%s',
                     (s, s + (r['ends_at'] - r['starts_at']), s + (r['blocked_until'] - r['starts_at']), r['id']))
        moved += 1
        notifications.notify(conn, str(r['user_id']), 'queue_changed',
                             {'jogo': r['title'], 'inicio_previsto': timeutil.fmt_time(s),
                              'mensagem': 'Sua vez foi antecipada porque um horário anterior foi liberado.'},
                             dedupe=f"queue_changed:{r['id']}:{int(s.timestamp())}", link=f"/sessoes/{r['id']}")
    if moved:
        recompute_queue(conn, console_id)
    return moved


def release_reservation(conn, r: dict, new_status: str, reason: str, by_user=None) -> None:
    n = timeutil.now()
    conn.execute('update reservations set status=%s, cancelled_at=%s, cancel_reason=%s, cancelled_by=%s, hold_expires_at=null where id=%s',
                 (new_status, n, reason, by_user, r['id']))
    conn.execute("update reservation_holds set released_at=coalesce(released_at,%s), release_reason=coalesce(release_reason,'cancelled') where reservation_id=%s", (n, r['id']))
    conn.execute("update coupon_redemptions set status='released' where reservation_id=%s and status='reserved'", (r['id'],))
    conn.execute("update payments set status='cancelled' where reservation_id=%s and status in ('created','pending')", (r['id'],))
    if r.get('rescheduled_from'):
        from . import streamer_commissions
        streamer_commissions.refresh(conn, r['id'])     # card 499: a remarcação caiu sem ser jogada
    recompute_queue(conn, r['console_id'])
    compact_queue(conn, r['console_id'])


def queue_snapshot(conn, console_id, viewer_id=None, now=None, *, game_id=None) -> dict:
    # Filtra só a leitura; posição, status e horários continuam sendo os reais do console.
    return public_entries(_queue_members(conn, console_id, now or timeutil.now()), viewer_id, game_id=game_id)


def public_entries(rows, viewer_id=None, *, game_id=None) -> dict:
    """Linhas da fila -> visão pública. Monta dicionários novos: as linhas podem estar no cache compartilhado."""
    return {r['id']: {'position': r['position'], 'status': r['status'], 'username': r['username'], 'minutes': r['minutes'],
                      'estimated_start_at': r['starts_at'].isoformat(), 'estimated_end_at': r['ends_at'].isoformat(),
                      'is_me': viewer_id is not None and str(r['user_id']) == str(viewer_id)}
            for r in rows
            if game_id is None or str(r['game_id']) == str(game_id)}


def public_queue(conn, console_id, viewer_id=None, *, game_id=None) -> list[dict]:
    """Fila pública: somente nomes públicos (sem e-mail/nome civil)."""
    return list(queue_snapshot(conn, console_id, viewer_id, game_id=game_id).values())


def _longest_free(conn, console_id, window, setup: int, lead: datetime, maximum: int, minimum: int = 0,
                  extra: timedelta = timedelta(0)) -> int:
    start = max(window['starts_at'], _ceil_minute(lead))
    upper = min(maximum, int((window['ends_at'] - start).total_seconds() // 60))
    while minimum < upper:
        duration = (minimum + upper + 1) // 2
        if earliest_in_window(conn, console_id, start, window['ends_at'], duration, setup, lead, extra=extra) is not None:
            minimum = duration
        else:
            upper = duration - 1
    return minimum


AVAILABILITY_CACHE_TTL_SECONDS = 5.0
_AVAILABILITY_CACHE_MAX_ENTRIES = 512
_availability_cache_lock = threading.Lock()
_availability_cache: dict[tuple, tuple[float, datetime, dict]] = {}


def clear_availability_cache() -> None:
    """Limpa o cache em memória de disponibilidade (usado em testes)."""
    with _availability_cache_lock:
        _availability_cache.clear()


def _longest_free_from_data(console: dict, window: dict, setup: int, lead: datetime, maximum: int,
                            hours: list[dict], busy: list[tuple[datetime, datetime]],
                            minimum: int = 0, extra: timedelta = timedelta(0)) -> int:
    start = max(window['starts_at'], _ceil_minute(lead))
    upper = min(maximum, int((window['ends_at'] - start).total_seconds() // 60))
    a, b = start, window['ends_at']
    if console['operating_starts_at']:
        a, b = max(a, console['operating_starts_at']), min(b, console['operating_ends_at'])
    t = _ceil_minute(max(a, lead))
    while minimum < upper:
        duration = (minimum + upper + 1) // 2
        if timedelta(minutes=duration) <= b - t and _first_free_start(t, b, duration, setup, extra, hours, busy) is not None:
            minimum = duration
        else:
            upper = duration - 1
    return minimum


def _now_status(console: dict, windows: list, queue_rows: list, busy_of, hours: list, setup: int, bonus: timedelta,
                queue_lead: datetime, scheduled_lead: datetime, n: datetime, today: tuple[datetime, datetime], closed) -> dict:
    """Card 500: o console agora (livre, em uso ou fora do ar) e os próximos inícios livres de hoje.

    Só estado, horários e tamanho da fila: nunca o nome de quem joga. Usa o que a página do jogo já carregou."""
    day_start, day_end = today
    ranges = []
    for w in windows:
        start, end = max(w['starts_at'], day_start), min(w['ends_at'], day_end)
        if console['operating_starts_at']:
            start, end = max(start, console['operating_starts_at']), min(end, console['operating_ends_at'])
        if start < end:
            ranges.append((start, end))

    def first_free(not_before: datetime) -> datetime | None:
        for a, b in ranges:
            start = _first_free_start(_ceil_minute(max(a, not_before)), b, MINIMUM_BOOKING_MINUTES, setup, bonus, hours, busy_of())
            if start is not None:
                return start
        return None

    current = next((r for r in queue_rows if r['playing'] or r['starts_at'] <= n < r['ends_at']), None)
    first = first_free(queue_lead)
    free = first is not None and first <= _ceil_minute(queue_lead) + timedelta(minutes=1)
    # "Fora do ar" só quando o console não está em operação agora. Checkout de outra pessoa, reserva próxima
    # ou preparação ocupam um console que está no ar.
    t = _ceil_minute(queue_lead)
    block = timedelta(minutes=MINIMUM_BOOKING_MINUTES + setup) + bonus
    if free:
        state = 'free'
    elif current or (any(a <= t < b for a, b in ranges)
                     and (not hours or _within_hours(hours, t, t + timedelta(minutes=1)))
                     and any(s < t + block and e > t for s, e in busy_of())
                     and not closed()):
        state = 'busy'
    else:
        state = 'off'
    slots: list[str] = []
    not_before = max(queue_lead, scheduled_lead)
    while len(slots) < 4 and (start := first_free(not_before)) is not None:
        slots.append(start.isoformat())
        not_before = start + timedelta(minutes=30)
    busy_now = state == 'busy'
    return {'state': state,
            'until': first.isoformat() if first and not free else None,
            'started_at': current['starts_at'].isoformat() if busy_now and current else None,
            'ends_at': current['ends_at'].isoformat() if busy_now and current else None,
            'slots': slots,
            'waiting': sum(1 for r in queue_rows if r is not current and r['starts_at'] < day_end)}


def _materialize_availability(cached: dict, viewer_id, n: datetime) -> dict:
    consoles_out = []
    viewer_str = str(viewer_id) if viewer_id is not None else None
    for item in cached['consoles']:
        info = copy.deepcopy(item['info'])
        q = [
            {**entry, 'is_me': viewer_str is not None and uid == viewer_str}
            for entry, uid in item['game_q']
        ]
        info['queue'] = q
        info['queue_size'] = len(q)
        info['playing_now'] = next((entry['username'] for entry, _ in item['full_q'] if entry['status'] == 'playing'), None)
        consoles_out.append(info)
    return {'server_time': n.isoformat(), 'consoles': consoles_out, 'notice': cached['notice']}


def availability_summary(conn, game: dict, *, offers=None, viewer_id=None, target_date: date | None = None,
                         offer_key: tuple | None = None, batch=None) -> dict:
    """Informações explícitas de disponibilidade por console para a página do jogo."""
    n = timeutil.now()
    offers_key = (
        tuple((o['minutes'], o['price_cents'], o.get('promo')) for o in offers)
        if offers is not None else None
    )
    cache_key = (str(game['id']), game['title'], game['min_minutes'], game['max_minutes'],
                 target_date.isoformat() if target_date else None, offers_key,
                 game_offerings.offer_cache_key(conn, game['id']) if offer_key is None else offer_key)
    mono_now = time.monotonic()
    with _availability_cache_lock:
        entry = _availability_cache.get(cache_key)
        if entry is not None:
            cached_mono, cached_now, cached_payload = entry
            if (mono_now - cached_mono < AVAILABILITY_CACHE_TTL_SECONDS
                    and abs((n - cached_now).total_seconds()) < AVAILABILITY_CACHE_TTL_SECONDS):
                return _materialize_availability(cached_payload, viewer_id, n)
            _availability_cache.pop(cache_key, None)

    st = batch.settings() if batch is not None else get_settings(conn)
    lead = n + timedelta(minutes=int(st['queue_lead_minutes']))
    setup = int(st['setup_minutes'])
    consoles = batch.consoles(game['id']) if batch is not None else eligible_consoles(conn, game['id'])
    if offers is None:
        offers = batch.offers(game, consoles) if batch is not None else offered_minutes(conn, game)
    bonus = join_bonus(st)
    local_n = timeutil.local(n)
    day_start = (local_n.replace(hour=0, minute=0, second=0, microsecond=0) if target_date is None else
                 local_n.replace(year=target_date.year, month=target_date.month, day=target_date.day,
                                 hour=0, minute=0, second=0, microsecond=0))
    day_lead = max(lead, day_start)
    windows_by_console: dict = {}
    hours_by_console: dict = {}
    queue_by_console: dict = {}
    rates_by_console: dict = {}
    batch_ctx = None
    if consoles:
        if batch is not None:
            batch_ctx = batch.availability_context(game['id'], consoles, n)
            windows_by_console = batch_ctx['windows']
            hours_by_console = batch_ctx['hours']
            queue_by_console = batch_ctx['queue']
            rates_by_console = batch_ctx['rates']
        else:
            console_ids = [c['id'] for c in consoles]
            for w in conn.execute('''
                select console_id, starts_at, ends_at from console_game_assignments
                where console_id = any(%s) and game_id=%s and status='active' and ends_at>%s
                order by console_id, starts_at
            ''', (console_ids, game['id'], n)).fetchall():
                windows_by_console.setdefault(w['console_id'], []).append(w)
            for h in conn.execute(
                'select console_id, weekday, opens_at, closes_at from console_operating_hours where console_id = any(%s)',
                (console_ids,),
            ).fetchall():
                hours_by_console.setdefault(h['console_id'], []).append(h)
            for q_row in conn.execute(
                """select r.console_id, r.id, r.user_id, r.game_id, r.starts_at, r.ends_at, r.minutes, u.username,
                          s.status='active' and s.contract_starts_at <= %s and s.contract_ends_at > %s as playing
                   from reservations r join users u on u.id=r.user_id
                   left join game_sessions s on s.reservation_id=r.id
                   where r.console_id = any(%s) and r.status in ('confirmed','active') and r.ends_at > %s
                   order by r.console_id, r.starts_at, r.id""",
                (n, n, console_ids, n),
            ).fetchall():
                queue_by_console.setdefault(q_row['console_id'], []).append(q_row)
            owner_cids = [c['id'] for c in consoles if c['owner_user_id'] is not None]
            if offers and owner_cids:
                for rate_row in conn.execute('''
                    select c.id as console_id, c.owner_user_id, r.min_minutes, r.max_minutes, r.rate_unit, r.rate_cents, r.paused
                    from consoles c left join owner_console_rates r on r.console_id=c.id where c.id = any(%s)
                ''', (owner_cids,)).fetchall():
                    rates_by_console[rate_row['console_id']] = rate_row

    cached_consoles = []
    horizon = n + timedelta(days=st['booking_horizon_days'])
    day_end = min(day_start + timedelta(days=1), horizon)
    today_start, today_end = _today_bounds(n, horizon)
    scheduled_lead = _ceil_minute(n + timedelta(minutes=int(st['scheduled_lead_minutes'])))
    notice = 'Previsões dependem de reservas anteriores e de ajustes operacionais; o horário só é garantido após a confirmação do pagamento.'

    for c in consoles:
        windows = windows_by_console.get(c['id'], [])
        console_busy: list[tuple[datetime, datetime]] | None = None
        agent_busy: list[tuple[datetime, datetime]] = []

        def get_busy() -> list[tuple[datetime, datetime]]:
            nonlocal console_busy
            if console_busy is None:
                if batch_ctx is not None:
                    console_busy = batch_ctx['busy'].get(c['id'], [])
                else:
                    range_start = min(lead, day_lead, scheduled_lead)
                    range_end = max([horizon, *(w['ends_at'] for w in windows)]) + timedelta(minutes=setup) + bonus
                    console_busy = _busy(conn, c['id'], range_start, range_end, agent_intervals=agent_busy)
            return console_busy

        cur = next((w for w in windows if w['starts_at'] <= n), None)
        nxt = next((w for w in windows if w['starts_at'] > n), None)
        platform_rate = st['booking_rate_cents_per_minute'] and c['owner_user_id'] is None
        maximum = MAX_PRICE_CENTS // platform_rate if platform_rate else game['max_minutes']
        info = {'console_id': str(c['id']), 'console_name': c['name'], 'console_code': c['code'],
                'owner_label': console_owner_label(c), 'messages': [],
                'current_window': None, 'next_window': None, 'packages': []}
        info['scheduled_windows'] = []
        for window in windows:
            if window['starts_at'] >= today_end:
                break
            if window['ends_at'] <= today_start:
                continue
            start = max(window['starts_at'], today_start, scheduled_lead, c['operating_starts_at'] or scheduled_lead)
            end = min(window['ends_at'], today_end, c['operating_ends_at'] or today_end)
            # Card 509: o horário semanal do console também limita o que a tela anuncia.
            for a, b in _clip_to_hours(hours_by_console.get(c['id'], []), start, end):
                if batch_ctx is None:
                    get_busy()
                busy = batch_ctx['agent_busy'].get(c['id'], []) if batch_ctx is not None else agent_busy
                for free_start, free_end in _subtract_intervals(a, b, busy):
                    if free_end - free_start >= timedelta(minutes=1):
                        info['scheduled_windows'].append({'starts_at': free_start.isoformat(), 'ends_at': free_end.isoformat()})

        raw_q = queue_by_console.get(c['id'], [])
        playing_seen = False
        full_q_items: list[tuple[dict, str]] = []
        game_q_items: list[tuple[dict, str]] = []
        for i, qr in enumerate(raw_q, start=1):
            q_status = 'playing' if qr['playing'] else 'next' if i == 1 or (i == 2 and playing_seen) else 'waiting'
            playing_seen = playing_seen or bool(qr['playing'])
            entry = {
                'position': i,
                'status': q_status,
                'username': qr['username'],
                'minutes': qr['minutes'],
                'estimated_start_at': qr['starts_at'].isoformat(),
                'estimated_end_at': qr['ends_at'].isoformat(),
            }
            uid_str = str(qr['user_id'])
            full_q_items.append((entry, uid_str))
            if str(qr['game_id']) == str(game['id']):
                game_q_items.append((entry, uid_str))

        hours = hours_by_console.get(c['id'], [])
        def closed_now(console_id=c['id']) -> bool:
            """Manutenção ou bloqueio em andamento."""
            if batch_ctx is not None:
                block = batch_ctx['maintenance_block']
                if block and block[0] <= lead and (block[1] is None or lead < block[1]):
                    return True
                return any(s <= lead < e for s, e in batch_ctx['blackouts'].get(console_id, ()))
            block = maintenance.booking_block(conn)
            if block and block[0] <= lead and (block[1] is None or lead < block[1]):
                return True
            return conn.execute(
                """select 1 from blackout_windows where console_id in (select public.physical_console_ids(%s))
                   and status='active' and starts_at <= %s and ends_at > %s limit 1""",
                (console_id, lead, lead)).fetchone() is not None

        info['now_status'] = _now_status(c, windows, raw_q, get_busy, hours, setup, bonus, lead, scheduled_lead, n,
                                         (today_start, today_end), closed_now)
        if cur:
            remaining = int((cur['ends_at'] - n).total_seconds() // 60)
            info['current_window'] = {'starts_at': cur['starts_at'].isoformat(), 'ends_at': cur['ends_at'].isoformat(),
                                      'remaining_minutes': remaining}
            info['messages'].append(f"{game['title']} disponível até {timeutil.fmt(cur['ends_at'])} (horário de Brasília).")
            info['messages'].append(f'Restam {timeutil.fmt_minutes(remaining)} para o encerramento da janela atual.')
            longest = _longest_free_from_data(c, cur, setup, lead, maximum, hours, get_busy())
            info['last_free_minutes'] = longest
            if remaining <= 120:
                info['messages'].append(f"Atenção: o jogo ficará disponível somente até às {timeutil.fmt_time(cur['ends_at'])}.")
            if longest and offers and longest < max(o['minutes'] for o in offers):
                info['messages'].append(f'Último período livre nesta janela: {longest} minutos.')
            if not longest:
                info['messages'].append('Indisponível para novas reservas nesta janela.')
        if nxt:
            info['next_window'] = {'starts_at': nxt['starts_at'].isoformat(), 'ends_at': nxt['ends_at'].isoformat()}
            if not cur:
                info['last_free_minutes'] = _longest_free_from_data(c, nxt, setup, lead, maximum, hours, get_busy())
                info['messages'].append(f"Próxima disponibilidade: {timeutil.fmt(nxt['starts_at'])}.")
        if platform_rate:
            longest = 0
            if day_end > day_start:
                for window in windows:
                    if window['starts_at'] >= day_end:
                        break
                    if window['ends_at'] <= day_start:
                        continue
                    day_window = {'starts_at': max(window['starts_at'], day_start),
                                  'ends_at': min(window['ends_at'], day_end)}
                    longest = _longest_free_from_data(c, day_window, setup, day_lead, maximum, hours, get_busy(), longest, bonus)
                    if longest == maximum:
                        break
            info['queue_max_minutes'] = longest
        # A disponibilidade usa os mesmos intervalos para todas as durações.
        queue_windows = []
        for window in windows if offers and day_end > day_start else []:
            if window['starts_at'] >= day_end:
                break
            if window['ends_at'] <= day_start:
                continue
            start, end = max(window['starts_at'], day_start), min(window['ends_at'], day_end)
            if c['operating_starts_at']:
                start, end = max(start, c['operating_starts_at']), min(end, c['operating_ends_at'])
            start = _ceil_minute(max(start, day_lead))
            if start < end:
                queue_windows.append((start, end))
        owner_rate = rates_by_console.get(c['id']) if offers and c['owner_user_id'] is not None else None
        busy_all = get_busy() if queue_windows else []
        for o in offers:
            minutes = o['minutes']
            start = None
            for a, b in queue_windows:
                if b - a < timedelta(minutes=minutes):
                    continue
                start = _first_free_start(a, b, minutes, setup, bonus, hours, busy_all)
                if start is not None:
                    break
            if owner_rate:
                pkg = _owner_package(game, owner_rate, minutes)
            elif batch is not None:
                pkg = batch.resolve_package(game, c['id'], c['platform_id'], minutes, start or n)
            else:
                pkg = resolve_package(conn, game, c['id'], c['platform_id'], minutes, start or n, check_rate=False)
            if not pkg:
                continue
            info['packages'].append({'minutes': minutes, 'price_cents': pkg['price_cents'], 'fits': start is not None,
                                     'estimated_start_at': start.isoformat() if start else None,
                                     'estimated_end_at': (start + timedelta(minutes=minutes)).isoformat() if start else None})
        cached_consoles.append({'info': info, 'full_q': full_q_items, 'game_q': game_q_items})

    cached_payload = {'consoles': cached_consoles, 'notice': notice}
    store_mono = time.monotonic()
    with _availability_cache_lock:
        if len(_availability_cache) >= _AVAILABILITY_CACHE_MAX_ENTRIES:
            expired_keys = [
                k for k, (cm, cn, _) in _availability_cache.items()
                if (store_mono - cm >= AVAILABILITY_CACHE_TTL_SECONDS
                    or abs((n - cn).total_seconds()) >= AVAILABILITY_CACHE_TTL_SECONDS)
            ]
            for k in expired_keys:
                _availability_cache.pop(k, None)
            if len(_availability_cache) >= _AVAILABILITY_CACHE_MAX_ENTRIES:
                _availability_cache.clear()
        _availability_cache[cache_key] = (store_mono, n, cached_payload)
    return _materialize_availability(cached_payload, viewer_id, n)
