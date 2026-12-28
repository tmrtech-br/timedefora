"""Card 537 (parte 2): dados de disponibilidade de todos os cards numa quantidade fixa de consultas.

Somente leitura, para as listas públicas (home e catálogo) e o card da página do jogo (card 588). Reserva,
fila, cotação e a disponibilidade por console continuam usando as funções de `scheduling`, que consultam e
travam no momento. As regras (filtro de console,
ofertas, primeiro horário livre, capacidade do agente) são as mesmas; `tests/test_card537_batch.py`
compara este caminho com o caminho jogo a jogo.
"""
from collections import defaultdict
from datetime import datetime, timedelta

from ..core import timeutil
from . import agent_capacity, game_offerings, maintenance, scheduling
from .settings_store import get_settings


class LiveBatch:
    """Carrega cada grupo de dados na primeira vez que um card precisar dele (cards em cache não consultam)."""

    def __init__(self, conn, games: list[dict]):
        self._conn = conn
        self._games = list(games)
        self._cache: dict = {}

    def _once(self, key: str, loader):
        if key not in self._cache:
            self._cache[key] = loader()
        return self._cache[key]

    @property
    def used(self) -> bool:
        """Algum card já carregou os consoles neste pedido (card vindo do cache não consulta nada)."""
        return 'eligible' in self._cache

    # -- consoles e vínculos -------------------------------------------------
    def _eligible(self) -> list[dict]:
        # Um jogo só (página do jogo): só os consoles dele, para não pagar pelos consoles dos outros jogos.
        only = self._games[0]['id'] if len(self._games) == 1 else None
        return self._once('eligible', lambda: scheduling.eligible_consoles(self._conn, only))

    def _assignments(self) -> list[dict]:
        def load():
            return self._conn.execute(
                f"""select a.id, a.console_id, a.game_id, a.starts_at, a.ends_at, c.status console_status,
                           {game_offerings.recognized_sql()} recognized
                    from console_game_assignments a join consoles c on c.id=a.console_id
                    where a.game_id = any(%s::uuid[]) and a.status='active' and a.ends_at > %s
                    order by a.starts_at""",
                ([g['id'] for g in self._games], timeutil.now())).fetchall()
        return self._once('assignments', load)

    def consoles(self, game_id) -> list[dict]:
        linked = self._once('linked', lambda: {(str(a['console_id']), str(a['game_id']))
                                               for a in self._assignments() if a['recognized']})
        return [c for c in self._eligible() if (str(c['id']), str(game_id)) in linked]

    def in_maintenance(self, game_id) -> bool:
        return any(str(a['game_id']) == str(game_id) and a['console_status'] == 'maintenance'
                   for a in self._assignments())

    # -- fila e preços -------------------------------------------------------
    def queue(self, consoles: list[dict]) -> tuple[int, bool]:
        """(tamanho da fila, alguém jogando) somando os consoles do jogo."""
        def load():
            rows = self._conn.execute(
                """select console_id, count(*) filter (where status in ('next','waiting')) waiting,
                          count(*) filter (where status='playing') playing
                   from queue_entries where console_id = any(%s) and status in ('playing','next','waiting')
                   group by console_id""", ([c['id'] for c in self._eligible()],)).fetchall()
            return {r['console_id']: r for r in rows}
        counts = self._once('queue', load)
        rows = [counts[c['id']] for c in consoles if c['id'] in counts]
        playing = sum(r['playing'] for r in rows)
        return sum(r['waiting'] for r in rows) + playing, playing > 0

    def offers(self, game: dict, consoles: list[dict]) -> list[dict]:
        def packages():
            n = timeutil.now()
            rows = self._conn.execute(
                """select g.id game_id, p.minutes, min(p.price_cents) price_cents, bool_or(p.is_promotion) promo
                   from unnest(%s::uuid[], %s::int[], %s::int[]) as g(id, low, high)
                   join price_packages p on (p.game_id is null or p.game_id=g.id) and p.minutes between g.low and g.high
                   where p.active and (p.valid_from is null or p.valid_from <= %s)
                     and (p.valid_until is null or p.valid_until > %s)
                   group by g.id, p.minutes order by g.id, p.minutes""",
                ([g['id'] for g in self._games],
                 [max(scheduling.MINIMUM_BOOKING_MINUTES, g['min_minutes']) for g in self._games],
                 [g['max_minutes'] for g in self._games], n, n)).fetchall()
            out = defaultdict(list)
            for r in rows:
                out[str(r['game_id'])].append({k: r[k] for k in ('minutes', 'price_cents', 'promo')})
            return out

        def rates():
            out = defaultdict(list)
            for r in self._conn.execute(
                    """select console_id, min_minutes, max_minutes, rate_unit, rate_cents from owner_console_rates
                       where not paused and console_id=any(%s)""", ([c['id'] for c in self._eligible()],)).fetchall():
                out[r['console_id']].append(r)
            return out

        by_game, by_console = self._once('packages', packages), self._once('rates', rates)
        return scheduling._merge_offers(game, by_game.get(str(game['id']), []),
                                        [r for c in consoles for r in by_console.get(c['id'], [])])

    # -- primeiro horário livre ----------------------------------------------
    def first_start(self, game_id, minutes: int, consoles: list[dict]) -> datetime | None:
        """Mesmo resultado de `find_slots(modo 'queue')[0].start`."""
        agenda = self._once('agenda', self._load_agenda)
        best = None
        for console in consoles:
            for window in agenda['windows'].get((console['id'], str(game_id)), ()):
                start = self._earliest(agenda, console, window, minutes)
                if start is not None:
                    best = start if best is None else min(best, start)
                    break  # primeira janela viável deste console
        return best

    def _load_agenda(self) -> dict:
        conn, st, n = self._conn, get_settings(self._conn), timeutil.now()
        setup, bonus = int(st['setup_minutes']), scheduling.join_bonus(st)
        horizon = n + timedelta(days=int(st['booking_horizon_days']))
        not_before = n + timedelta(minutes=int(st['queue_lead_minutes']))
        eligible = {c['id']: c for c in self._eligible()}
        windows = defaultdict(list)
        last_end = horizon
        for a in self._assignments():  # já em ordem de starts_at
            if a['console_id'] in eligible and a['starts_at'] < horizon:
                windows[(a['console_id'], str(a['game_id']))].append(a)
                last_end = max(last_end, a['ends_at'])
        # Um intervalo só, que cobre todas as janelas: o que sobra fora de cada uma não altera o resultado.
        low, high = scheduling._ceil_minute(not_before), last_end + timedelta(minutes=setup) + bonus
        ids = list(eligible)
        busy = self._busy(ids, low, high)
        hours = defaultdict(list)
        for row in conn.execute('''select console_id, weekday, opens_at, closes_at from console_operating_hours
                                   where console_id=any(%s)''', (ids,)).fetchall():
            hours[row['console_id']].append(row)
        block = maintenance.booking_block(conn)
        if block:
            for cid in ids:
                busy[cid].append((block[0], high if block[1] is None else block[1]))
        for cid, spans in self._agent_busy(ids, low, high).items():
            busy[cid].extend(spans)
        return {'windows': windows, 'busy': {cid: sorted(spans) for cid, spans in busy.items()}, 'hours': hours,
                'setup': setup, 'bonus': bonus, 'not_before': not_before}

    def _earliest(self, agenda: dict, console: dict, window: dict, minutes: int) -> datetime | None:
        a, b = window['starts_at'], window['ends_at']
        if console['operating_starts_at']:
            a, b = max(a, console['operating_starts_at']), min(b, console['operating_ends_at'])
        t = scheduling._ceil_minute(max(a, agenda['not_before']))
        if timedelta(minutes=minutes) > b - t:
            return None
        cid = console['id']
        return scheduling._first_free_start(t, b, minutes, agenda['setup'], agenda['bonus'], agenda['hours'][cid],
                                            agenda['busy'].get(cid, []))

    def _busy(self, ids: list, a: datetime, b: datetime) -> dict:
        """`scheduling._busy` (reservas, bloqueios, sessões e preparo) de todos os consoles numa consulta."""
        n = timeutil.now()
        rows = self._conn.execute(
            """with phys as (select k.cid, p.id from unnest(%s::uuid[]) as k(cid)
                             cross join lateral public.physical_console_ids(k.cid) as p(id))
               select phys.cid, r.starts_at s, r.blocked_until e
                 from phys join reservations r on r.console_id=phys.id
                 where r.status = any(%s) and not (r.status='pending_payment' and r.hold_expires_at <= %s)
                   and r.starts_at < %s and r.blocked_until > %s
               union all
               select phys.cid, w.starts_at, w.ends_at
                 from phys join blackout_windows w on w.console_id=phys.id
                 where w.status='active' and w.starts_at < %s and w.ends_at > %s
               union all
               select phys.cid, greatest(s.contract_starts_at, %s), s.contract_ends_at
                 from phys join game_sessions s on s.console_id=phys.id
                 where s.status in ('ready','active') and s.contract_ends_at > %s
               union all
               select phys.cid, %s::timestamptz, %s::timestamptz + (p.attempt_until-clock_timestamp())
                 from phys join console_preparations p on p.console_id=phys.id
                 where p.attempt_until>clock_timestamp()""",
            (ids, list(scheduling.OCCUPYING), n, b, a, b, a, n, a, n, n)).fetchall()
        busy = defaultdict(list)
        for r in rows:
            busy[r['cid']].append((r['s'], r['e']))
        return busy

    def _agent_busy(self, ids: list, a: datetime, b: datetime) -> dict:
        """`agent_capacity.runtime_busy` de todos os consoles: 3 consultas em vez de 4 por console."""
        conn = self._conn
        agents = conn.execute(f"""
            select c.id, ag.id agent_id, ag.max_simultaneous_consoles capacity
            from consoles c left join console_connection_configs cfg on cfg.console_id=c.id
            join console_agents ag on ag.id={agent_capacity.AGENT_OF_CONSOLE}
            where c.id=any(%s)""", (ids,)).fetchall()
        if not agents:
            return {}
        prep = maintenance.preparation_margin(get_settings(conn))
        start = a - prep
        reservations, running = agent_capacity.runtime_rows(conn, list({r['agent_id'] for r in agents}),
                                                            start, b, prep)
        out = {}
        for r in agents:
            conflicts = agent_capacity.conflict_intervals(
                reservations.get(r['agent_id'], []), running.get(r['agent_id'], []),
                r['id'], r['capacity'], start, b)
            out[r['id']] = [(row['starts_at'], row['ends_at'] + prep) for row in conflicts]
        return out
