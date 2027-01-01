"""Reprodução e regressão do BUG-0092, sem banco, rede ou console físico."""
import ast
import copy
import threading
import time as _time
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

TZ = ZoneInfo('America/Fortaleza')


def _load_engine(now: datetime, hours: list[dict], busy: list[tuple[datetime, datetime]],
                 *, rate_cents_per_minute: int = 10):
    source = Path(__file__).parents[1] / 'app/services/scheduling.py'
    names = {'Slot', 'join_bonus', '_ceil_minute', '_within_hours', '_next_opening', '_clip_to_hours', '_subtract_intervals',
             '_first_free_start', 'earliest_in_window', '_today_bounds', 'find_slots', '_longest_free',
             'availability_summary', '_longest_free_from_data', '_materialize_availability', 'clear_availability_cache',
             '_now_status'}
    cache_vars = {'AVAILABILITY_CACHE_TTL_SECONDS', '_AVAILABILITY_CACHE_MAX_ENTRIES',
                  '_availability_cache_lock', '_availability_cache'}
    tree = ast.parse(source.read_text(encoding='utf-8'))
    nodes = [node for node in tree.body
             if (isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names)
             or (isinstance(node, (ast.Assign, ast.AnnAssign))
                 and (node.targets[0] if isinstance(node, ast.Assign) else node.target).id in cache_vars)]
    settings = dict(
        setup_minutes=0, join_bonus_seconds=0, queue_lead_minutes=0,
        scheduled_lead_minutes=15, booking_horizon_days=7,
        booking_rate_cents_per_minute=rate_cents_per_minute,
    )
    console = dict(
        id='console', code='C1', name='Console', platform_id='ps5',
        owner_user_id=None, operating_starts_at=None, operating_ends_at=None,
    )
    ns = dict(
        copy=copy, threading=threading, time=_time,
        agent_capacity=SimpleNamespace(runtime_busy=lambda *args: []),
        game_offerings=SimpleNamespace(offer_cache_key=lambda conn, game_id: ()),
        date=date, datetime=datetime, timedelta=timedelta, dataclass=dataclass,
        MAX_PRICE_CENTS=2_147_483_647, MINIMUM_BOOKING_MINUTES=10,
        timeutil=SimpleNamespace(
            now=lambda: now,
            local=lambda dt: dt.astimezone(TZ),
            fmt=lambda dt: dt.astimezone(TZ).strftime('%d/%m/%Y às %H:%M'),
            fmt_time=lambda dt: dt.astimezone(TZ).strftime('%H:%M'),
            fmt_minutes=lambda m: f'{m} min',
        ),
        get_settings=lambda conn: settings,
        _hours=lambda conn, cid: hours,
        _busy=lambda conn, cid, a, b, exclude_reservation=None, **kwargs: busy,
        eligible_consoles=lambda conn, gid, cid=None, lock=False: [console],
        offered_minutes=lambda conn, game: [],
        console_owner_label=lambda c: 'Time de Fora',
        public_queue=lambda conn, cid, viewer_id=None, game_id=None: [],
    )
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'), ns)
    return ns, console


def _conn(window: dict, console: dict, hours=()):
    class Conn:
        def execute(self, sql, args):
            if 'from console_game_assignments' in sql:
                return SimpleNamespace(fetchall=lambda: [dict(window, console_id=console['id'])])
            if 'from console_operating_hours' in sql:
                return SimpleNamespace(fetchall=lambda: [dict(h, console_id=console['id']) for h in hours])
            if 'from reservations r join users' in sql:
                return SimpleNamespace(fetchall=lambda: [])
            if 'from consoles where id=' in sql:
                return SimpleNamespace(fetchone=lambda: console)
            raise AssertionError(f'Consulta inesperada: {sql}')

    return Conn()


def test_queue_refuses_duration_above_today_remaining():
    """Aceite do card: 31 minutos não cabem nos 30 restantes de hoje."""
    now = datetime(2026, 12, 2, 21, tzinfo=TZ)
    window = dict(id='assignment', starts_at=now - timedelta(days=1),
                  ends_at=now + timedelta(days=3))
    hours = [dict(weekday=day, opens_at=time(18), closes_at=time(22)) for day in range(7)]
    busy = [(now + timedelta(minutes=30), now + timedelta(hours=1))]
    ns, console = _load_engine(now, hours, busy)

    slots = ns['find_slots'](_conn(window, console, hours), 'game', 31, 'queue', consoles=[console], daily=True)
    assert not slots, (
        'Duração acima dos 30 minutos restantes de hoje foi transferida para '
        f'{slots[0].start.isoformat()}; cumprir o aceite exige restringir a fila.'
    )


def test_queue_accepts_duration_within_today_remaining():
    """Duração dentro do restante de hoje (30 min antes da reserva das 21:30) é aceita."""
    now = datetime(2026, 12, 2, 21, tzinfo=TZ)
    window = dict(id='assignment', starts_at=now - timedelta(days=1),
                  ends_at=now + timedelta(days=3))
    hours = [dict(weekday=day, opens_at=time(18), closes_at=time(22)) for day in range(7)]
    busy = [(now + timedelta(minutes=30), now + timedelta(hours=1))]
    ns, console = _load_engine(now, hours, busy)

    slots = ns['find_slots'](_conn(window, console, hours), 'game', 30, 'queue', consoles=[console], daily=True)
    assert len(slots) == 1
    assert slots[0].start == now
    assert slots[0].end == now + timedelta(minutes=30)


def test_closed_day_returns_zero_minutes_and_no_slots():
    """Dia fechado (sem faixa no dia da semana) devolve 0 minutos e recusa fila no dia."""
    now = datetime(2026, 12, 2, 21, tzinfo=TZ)  # quarta-feira (weekday % 7 == 3)
    window = dict(id='assignment', starts_at=now - timedelta(days=1),
                  ends_at=now + timedelta(days=3))
    hours = [dict(weekday=day, opens_at=time(18), closes_at=time(22))
             for day in range(7) if day != 3]
    ns, console = _load_engine(now, hours, [])
    game = dict(id='game', title='Jogo', min_minutes=1, max_minutes=480)
    conn = _conn(window, console, hours)

    summary = ns['availability_summary'](conn, game, offers=[])
    assert summary['consoles'][0]['queue_max_minutes'] == 0
    assert not ns['find_slots'](conn, 'game', 15, 'queue', consoles=[console], daily=True)

    # Amanhã (quinta-feira, aberta 18:00-22:00) tem 240 minutos ao escolher a data.
    tomorrow = date(2026, 12, 3)
    summary_tomorrow = ns['availability_summary'](conn, game, offers=[], target_date=tomorrow)
    assert summary_tomorrow['consoles'][0]['queue_max_minutes'] == 240
    slots_tomorrow = ns['find_slots'](conn, 'game', 240, 'queue', consoles=[console], target_date=tomorrow)
    assert len(slots_tomorrow) == 1
    assert slots_tomorrow[0].start == datetime(2026, 12, 3, 18, tzinfo=TZ)


def test_availability_summary_respects_existing_reservation():
    """Vínculo de vários dias, 18h-22h, agora 21h, reserva 21h30-22h -> teto diário de 30 min."""
    now = datetime(2026, 12, 2, 21, tzinfo=TZ)
    window = dict(id='assignment', starts_at=now - timedelta(days=1),
                  ends_at=now + timedelta(days=3))
    hours = [dict(weekday=day, opens_at=time(18), closes_at=time(22)) for day in range(7)]
    busy = [(now + timedelta(minutes=30), now + timedelta(hours=1))]
    ns, console = _load_engine(now, hours, busy)
    game = dict(id='game', title='Jogo', min_minutes=1, max_minutes=480)

    summary = ns['availability_summary'](_conn(window, console, hours), game, offers=[])
    assert summary['consoles'][0]['queue_max_minutes'] == 30


def test_horizon_search_still_finds_next_day_when_today_closed():
    """Sem daily=True (card do catálogo e remarcação), find_slots continua achando o próximo dia aberto."""
    now = datetime(2026, 12, 2, 21, tzinfo=TZ)  # quarta-feira (weekday % 7 == 3)
    window = dict(id='assignment', starts_at=now - timedelta(days=1),
                  ends_at=now + timedelta(days=3))
    hours = [dict(weekday=day, opens_at=time(18), closes_at=time(22))
             for day in range(7) if day != 3]
    ns, console = _load_engine(now, hours, [])

    slots = ns['find_slots'](_conn(window, console, hours), 'game', 30, 'queue', consoles=[console])
    assert len(slots) == 1
    assert slots[0].start == datetime(2026, 12, 3, 18, tzinfo=TZ)


def test_faixas_marcadas_reutilizam_consulta_de_capacidade_e_separam_bloqueio_local():
    now = datetime(2026, 12, 2, 21, tzinfo=TZ)
    window = dict(id='assignment', starts_at=now, ends_at=now + timedelta(hours=1))
    ns, console = _load_engine(now, [], [])
    calls = []
    agent_span = (now + timedelta(minutes=40), now + timedelta(minutes=50))
    local_span = (now + timedelta(minutes=20), now + timedelta(minutes=30))
    def busy(conn, cid, a, b, exclude_reservation=None, *, agent_intervals=None):
        calls.append((a, b))
        if agent_intervals is not None:
            agent_intervals.append(agent_span)
        return [local_span, agent_span]
    ns['_busy'] = busy
    summary = ns['availability_summary'](_conn(window, console), dict(id='game', title='Jogo', min_minutes=1, max_minutes=120), offers=[])
    bands = summary['consoles'][0]['scheduled_windows']
    assert len(calls) == 1
    assert bands == [
        {'starts_at': (now + timedelta(minutes=15)).isoformat(), 'ends_at': (now + timedelta(minutes=40)).isoformat()},
        {'starts_at': (now + timedelta(minutes=50)).isoformat(), 'ends_at': (now + timedelta(minutes=60)).isoformat()},
    ]
