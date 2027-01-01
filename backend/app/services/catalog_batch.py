"""Card 537 (parte 2) / Card 588 / Card 590: dados de disponibilidade em lote numa quantidade fixa de consultas.

Somente leitura, para as listas públicas (home e catálogo), o card da página do jogo (card 588) e a
disponibilidade por console da página do jogo (card 590). Reserva, fila e cotação continuam usando as
funções de `scheduling`, que consultam e travam no momento. As regras (filtro de console, ofertas,
primeiro horário livre, bloqueios, pacotes por console e capacidade do agente) são as mesmas;
`tests/test_card537_batch.py` e `tests/test_card590_disponibilidade.py` comparam este caminho com o
caminho jogo a jogo / console a console.
"""
from collections import defaultdict
from datetime import datetime, timedelta

import psycopg

from ..core import timeutil
from . import agent_capacity, game_offerings, maintenance, scheduling
from .settings_store import get_settings


def _pipeline_fetchall(conn, specs: list[tuple[str, object]]) -> list[list[dict]]:
    """Executa SELECTs independentes numa única ida de rede quando o psycopg suporta pipeline."""
    if not specs:
        return []
    if len(specs) > 1 and isinstance(conn, psycopg.Connection) and psycopg.Pipeline.is_supported():
        with conn.pipeline():
            cursors = [conn.execute(q, p) for q, p in specs]
        out = []
        for cur in cursors:
            try:
                out.append(cur.fetchall())
            finally:
                cur.close()
        return out
    return [conn.execute(q, p).fetchall() for q, p in specs]


class _LazyLabels:
    """Fornece (plataformas, gêneros) sob demanda ao `catalog._card` sem consultar se o card veio do cache."""

    def __init__(self, batch: 'LiveBatch'):
        self._batch = batch

    def get(self, game_id: str):
        return self._batch._labels_for(game_id)


class LiveBatch:
    """Carrega cada grupo de dados na primeira vez que um card/disponibilidade precisar dele."""

    def __init__(self, conn, games: list[dict], *, include_detail: bool = False):
        self._conn = conn
        self._games = list(games)
        self._include_detail = bool(include_detail and len(self._games) == 1)
        self._cache: dict = {}

    def _once(self, key: str, loader):
        if key not in self._cache:
            self._cache[key] = loader()
        return self._cache[key]

    def settings(self) -> dict:
        return self._once('settings', lambda: get_settings(self._conn))

    @property
    def used(self) -> bool:
        """Algum card já carregou os consoles neste pedido (card vindo do cache não consulta nada)."""
        return 'eligible' in self._cache

    def lazy_labels(self):
        return _LazyLabels(self)

    def _labels_for(self, game_id: str) -> tuple[list[dict], list[str]]:
        if 'labels_single' in self._cache and len(self._games) == 1 and str(self._games[0]['id']) == str(game_id):
            return self._cache['labels_single']
        rows_p, rows_g = _pipeline_fetchall(self._conn, [
            ('''select p.code, p.name, p.family from game_platforms gp join platforms p on p.id=gp.platform_id
                where gp.game_id=%s order by p.name''', (game_id,)),
            ('''select g.name from game_genres gg join genres g on g.id=gg.genre_id
                where gg.game_id=%s order by g.name''', (game_id,)),
        ])
        val = (rows_p, [r['name'] for r in rows_g])
        if len(self._games) == 1 and str(self._games[0]['id']) == str(game_id):
            self._cache['labels_single'] = val
        return val

    # -- consoles e vínculos -------------------------------------------------
    def _eligible(self) -> list[dict]:
        # Um jogo só (página do jogo): só os consoles dele, para não pagar pelos consoles dos outros jogos.
        only = self._games[0]['id'] if len(self._games) == 1 else None
        return self._once('eligible', lambda: scheduling.eligible_consoles(self._conn, only))

    def _preload_detail(self, *, need_queue_counts: bool = False, need_labels: bool = False) -> None:
        """Card 590: carrega em uma única ida (pipeline) os lotes independentes do detalhe de um jogo."""
        if not self._include_detail or self._cache.get('_detail_preloaded'):
            return
        ids = [c['id'] for c in self._eligible()]
        if not ids:
            return
        self._cache['_detail_preloaded'] = True
        gid = self._games[0]['id']
        n = timeutil.now()
        specs: list[tuple[str, str, object]] = []
        if 'assignments' not in self._cache:
            specs.append(('assignments',
                """select a.id, a.console_id, a.game_id, a.starts_at, a.ends_at, c.status console_status
                   from console_game_assignments a join consoles c on c.id=a.console_id
                   where a.game_id = any(%s::uuid[]) and a.status='active' and a.ends_at > %s
                   order by a.starts_at""",
                ([gid], n)))
        if need_queue_counts and 'queue' not in self._cache:
            specs.append(('queue',
                """select console_id, count(*) filter (where status in ('next','waiting')) waiting,
                          count(*) filter (where status='playing') playing
                   from queue_entries where console_id = any(%s) and status in ('playing','next','waiting')
                   group by console_id""",
                (ids,)))
        if 'package_rows' not in self._cache:
            specs.append(('package_rows',
                """select id, minutes, price_cents, game_id, console_id, platform_id,
                          valid_from, valid_until, local_start_time, local_end_time, is_promotion
                   from price_packages
                   where active and (game_id is null or game_id = any(%s::uuid[]))""",
                ([gid],)))
        if 'rates' not in self._cache:
            specs.append(('rates',
                """select console_id, min_minutes, max_minutes, rate_unit, rate_cents, paused
                   from owner_console_rates where not paused and console_id = any(%s)""",
                (ids,)))
        if 'hours' not in self._cache:
            specs.append(('hours',
                '''select console_id, weekday, opens_at, closes_at from console_operating_hours
                   where console_id = any(%s)''',
                (ids,)))
        if 'agents' not in self._cache:
            specs.append(('agents',
                f"""select c.id, ag.id agent_id, ag.max_simultaneous_consoles capacity
                    from consoles c left join console_connection_configs cfg on cfg.console_id=c.id
                    join console_agents ag on ag.id={agent_capacity.AGENT_OF_CONSOLE}
                    where c.id = any(%s)""",
                (ids,)))
        if 'detail_queue_rows' not in self._cache:
            specs.append(('detail_queue_rows',
                """select r.console_id, r.id, r.user_id, r.game_id, r.starts_at, r.ends_at, r.minutes, u.username,
                          s.status='active' and s.contract_starts_at <= %s and s.contract_ends_at > %s as playing
                   from reservations r join users u on u.id=r.user_id
                   left join game_sessions s on s.reservation_id=r.id
                   where r.console_id = any(%s) and r.status in ('confirmed','active') and r.ends_at > %s
                   order by r.console_id, r.starts_at, r.id""",
                (n, n, ids, n)))
        if need_labels and 'labels_single' not in self._cache:
            specs.append(('labels_p',
                '''select p.code, p.name, p.family from game_platforms gp join platforms p on p.id=gp.platform_id
                   where gp.game_id=%s order by p.name''',
                (gid,)))
            specs.append(('labels_g',
                '''select g.name from game_genres gg join genres g on g.id=gg.genre_id
                   where gg.game_id=%s order by g.name''',
                (gid,)))
        if not specs:
            return
        results = _pipeline_fetchall(self._conn, [(sql, params) for _, sql, params in specs])
        labels_p = labels_g = None
        for (name, _, _), rows in zip(specs, results):
            if name == 'queue':
                self._cache['queue'] = {r['console_id']: r for r in rows}
            elif name == 'rates':
                out = defaultdict(list)
                for r in rows:
                    out[r['console_id']].append(r)
                self._cache['rates'] = out
            elif name == 'hours':
                out = defaultdict(list)
                for r in rows:
                    out[r['console_id']].append(r)
                self._cache['hours'] = out
            elif name == 'detail_queue_rows':
                out = defaultdict(list)
                for r in rows:
                    out[r['console_id']].append(r)
                self._cache['detail_queue_rows'] = out
            elif name == 'labels_p':
                labels_p = rows
            elif name == 'labels_g':
                labels_g = [r['name'] for r in rows]
            else:
                self._cache[name] = rows
        if labels_p is not None and labels_g is not None:
            self._cache['labels_single'] = (labels_p, labels_g)

    def _assignments(self) -> list[dict]:
        def load():
            if self._include_detail:
                return self._conn.execute(
                    """select a.id, a.console_id, a.game_id, a.starts_at, a.ends_at, c.status console_status
                       from console_game_assignments a join consoles c on c.id=a.console_id
                       where a.game_id = any(%s::uuid[]) and a.status='active' and a.ends_at > %s
                       order by a.starts_at""",
                    ([g['id'] for g in self._games], timeutil.now())).fetchall()
            return self._conn.execute(
                f"""select a.id, a.console_id, a.game_id, a.starts_at, a.ends_at, c.status console_status,
                           {game_offerings.recognized_sql()} recognized
                    from console_game_assignments a join consoles c on c.id=a.console_id
                    where a.game_id = any(%s::uuid[]) and a.status='active' and a.ends_at > %s
                    order by a.starts_at""",
                ([g['id'] for g in self._games], timeutil.now())).fetchall()
        return self._once('assignments', load)

    def consoles(self, game_id) -> list[dict]:
        if self._include_detail and str(game_id) == str(self._games[0]['id']):
            return list(self._eligible())
        linked = self._once('linked', lambda: {(str(a['console_id']), str(a['game_id']))
                                               for a in self._assignments() if a['recognized']})
        return [c for c in self._eligible() if (str(c['id']), str(game_id)) in linked]

    def in_maintenance(self, game_id) -> bool:
        return any(str(a['game_id']) == str(game_id) and a['console_status'] == 'maintenance'
                   for a in self._assignments())

    # -- fila e preços -------------------------------------------------------
    def queue(self, consoles: list[dict]) -> tuple[int, bool]:
        """(tamanho da fila, alguém jogando) somando os consoles do jogo."""
        if self._include_detail:
            self._preload_detail(need_queue_counts=True, need_labels=True)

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

    def _package_rows(self) -> list[dict]:
        def load():
            return self._conn.execute(
                """select id, minutes, price_cents, game_id, console_id, platform_id,
                          valid_from, valid_until, local_start_time, local_end_time, is_promotion
                   from price_packages
                   where active and (game_id is null or game_id = any(%s::uuid[]))""",
                ([g['id'] for g in self._games],)).fetchall()
        return self._once('package_rows', load)

    def _rates(self) -> dict:
        def load():
            ids = [c['id'] for c in self._eligible()]
            if not ids:
                return {}
            out = defaultdict(list)
            for r in self._conn.execute(
                    """select console_id, min_minutes, max_minutes, rate_unit, rate_cents, paused
                       from owner_console_rates
                       where not paused and console_id=any(%s)""", (ids,)).fetchall():
                out[r['console_id']].append(r)
            return out
        return self._once('rates', load)

    def offers(self, game: dict, consoles: list[dict]) -> list[dict]:
        if self._include_detail and consoles:
            self._preload_detail()

        def packages():
            n = timeutil.now()
            rows = self._package_rows()
            out = {}
            for g in self._games:
                gid = str(g['id'])
                low = max(scheduling.MINIMUM_BOOKING_MINUTES, g['min_minutes'])
                high = g['max_minutes']
                by_min = {}
                for p in rows:
                    if p['game_id'] is not None and str(p['game_id']) != gid:
                        continue
                    m = p['minutes']
                    if not (low <= m <= high):
                        continue
                    if p['valid_from'] is not None and p['valid_from'] > n:
                        continue
                    if p['valid_until'] is not None and p['valid_until'] <= n:
                        continue
                    cur = by_min.get(m)
                    if cur is None:
                        by_min[m] = {'minutes': m, 'price_cents': p['price_cents'], 'promo': bool(p['is_promotion'])}
                    else:
                        if p['price_cents'] < cur['price_cents']:
                            cur['price_cents'] = p['price_cents']
                        if p['is_promotion']:
                            cur['promo'] = True
                out[gid] = [by_min[m] for m in sorted(by_min)]
            return out

        by_game, by_console = self._once('packages', packages), self._rates()
        return scheduling._merge_offers(game, by_game.get(str(game['id']), []),
                                        [r for c in consoles for r in by_console.get(c['id'], [])])

    def resolve_package(self, game: dict, console_id, platform_id, minutes: int, at: datetime) -> dict | None:
        """Mesma regra de `scheduling.resolve_package(..., check_rate=False)`, em memória sobre `_package_rows`."""
        if minutes < scheduling.MINIMUM_BOOKING_MINUTES:
            return None
        per_minute = self.settings()['booking_rate_cents_per_minute']
        if per_minute > 0:
            price = per_minute * minutes
            return {'id': None, 'price_cents': price} if 0 < price <= scheduling.MAX_PRICE_CENTS else None
        if not game['min_minutes'] <= minutes <= game['max_minutes']:
            return None
        lt = timeutil.local(at).time()
        gid, cid, pid = str(game['id']), str(console_id), str(platform_id)
        best = None
        best_key = None
        for p in self._package_rows():
            if p['minutes'] != minutes:
                continue
            if p['game_id'] is not None and str(p['game_id']) != gid:
                continue
            if p['console_id'] is not None and str(p['console_id']) != cid:
                continue
            if p['platform_id'] is not None and str(p['platform_id']) != pid:
                continue
            if p['valid_from'] is not None and p['valid_from'] > at:
                continue
            if p['valid_until'] is not None and p['valid_until'] <= at:
                continue
            if p['local_start_time'] is not None and not (p['local_start_time'] <= lt < p['local_end_time']):
                continue
            spec = ((p['game_id'] is not None) * 4
                    + (p['console_id'] is not None) * 2
                    + (p['platform_id'] is not None))
            key = (-spec, p['price_cents'])
            if best_key is None or key < best_key:
                best_key = key
                best = p
        return best

    # -- primeiro horário livre e disponibilidade por console ----------------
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

    def availability_context(self, game_id, consoles: list[dict], n: datetime) -> dict:
        """Reaproveita o lote do pedido para montar `scheduling.availability_summary` sem consultas por console."""
        if self._include_detail and consoles:
            self._preload_detail()
        agenda = self._once('agenda', self._load_agenda)
        eligible_ids = {c['id'] for c in consoles}
        windows: dict = defaultdict(list)
        for a in self._assignments():
            if a['console_id'] in eligible_ids and str(a['game_id']) == str(game_id) and a['ends_at'] > n:
                windows[a['console_id']].append(a)
        if 'detail_queue_rows' in self._cache:
            queue = self._cache['detail_queue_rows']
        else:
            queue = defaultdict(list)
            for q_row in self._conn.execute(
                """select r.console_id, r.id, r.user_id, r.game_id, r.starts_at, r.ends_at, r.minutes, u.username,
                          s.status='active' and s.contract_starts_at <= %s and s.contract_ends_at > %s as playing
                   from reservations r join users u on u.id=r.user_id
                   left join game_sessions s on s.reservation_id=r.id
                   where r.console_id = any(%s) and r.status in ('confirmed','active') and r.ends_at > %s
                   order by r.console_id, r.starts_at, r.id""",
                (n, n, [c['id'] for c in consoles], n),
            ).fetchall():
                queue[q_row['console_id']].append(q_row)
            self._cache['detail_queue_rows'] = queue
        raw_rates = self._rates()
        rates = {}
        for c in consoles:
            if c['owner_user_id'] is not None:
                found = raw_rates.get(c['id'])
                if found:
                    rates[c['id']] = {**found[0], 'owner_user_id': c['owner_user_id']}
                else:
                    rates[c['id']] = {'console_id': c['id'], 'owner_user_id': c['owner_user_id'],
                                      'min_minutes': None, 'max_minutes': None, 'rate_unit': None,
                                      'rate_cents': None, 'paused': None}
        return {
            'windows': windows,
            'hours': agenda['hours'],
            'queue': queue,
            'rates': rates,
            'busy': agenda['busy'],
            'agent_busy': agenda['agent_busy'],
            'blackouts': agenda['blackouts'],
            'maintenance_block': agenda['maintenance_block'],
        }

    def _hours(self, ids: list) -> dict:
        def load():
            out = defaultdict(list)
            for row in self._conn.execute(
                    '''select console_id, weekday, opens_at, closes_at from console_operating_hours
                       where console_id=any(%s)''', (ids,)).fetchall():
                out[row['console_id']].append(row)
            return out
        return self._once('hours', load)

    def _agents(self, ids: list) -> list[dict]:
        def load():
            return self._conn.execute(f"""
                select c.id, ag.id agent_id, ag.max_simultaneous_consoles capacity
                from consoles c left join console_connection_configs cfg on cfg.console_id=c.id
                join console_agents ag on ag.id={agent_capacity.AGENT_OF_CONSOLE}
                where c.id=any(%s)""", (ids,)).fetchall()
        return self._once('agents', load)

    def _load_agenda(self) -> dict:
        conn, st, n = self._conn, self.settings(), timeutil.now()
        setup, bonus = int(st['setup_minutes']), scheduling.join_bonus(st)
        horizon = n + timedelta(days=int(st['booking_horizon_days']))
        not_before = n + timedelta(minutes=int(st['queue_lead_minutes']))
        eligible = {c['id']: c for c in self._eligible()}
        windows = defaultdict(list)
        last_end = horizon
        for a in self._assignments():  # já em ordem de starts_at
            if a['console_id'] in eligible:
                if a['starts_at'] < horizon:
                    windows[(a['console_id'], str(a['game_id']))].append(a)
                last_end = max(last_end, a['ends_at'])
        # Um intervalo só, que cobre todas as janelas e `availability_summary` (a partir de `lead`).
        low = min(not_before, n + timedelta(minutes=int(st['scheduled_lead_minutes'])))
        high = last_end + timedelta(minutes=setup) + bonus
        ids = list(eligible)
        busy, blackouts = self._busy(ids, low, high) if ids else (defaultdict(list), defaultdict(list))
        hours = self._hours(ids) if ids else defaultdict(list)
        block = maintenance.booking_block(conn) if st.get(maintenance.KEY) else None
        if block:
            for cid in ids:
                busy[cid].append((block[0], high if block[1] is None else block[1]))
        agent_busy = self._agent_busy(ids, low, high) if ids else {}
        for cid, spans in agent_busy.items():
            busy[cid].extend(spans)
        return {'windows': windows, 'busy': {cid: sorted(spans) for cid, spans in busy.items()}, 'agent_busy': agent_busy,
                'blackouts': blackouts, 'maintenance_block': block, 'hours': hours,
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

    def _busy(self, ids: list, a: datetime, b: datetime) -> tuple[dict, dict]:
        """`scheduling._busy` (reservas, bloqueios, sessões e preparo) de todos os consoles numa consulta."""
        n = timeutil.now()
        rows = self._conn.execute(
            """with phys as (select k.cid, p.id from unnest(%s::uuid[]) as k(cid)
                             cross join lateral public.physical_console_ids(k.cid) as p(id))
               select phys.cid, 'other'::text kind, r.starts_at s, r.blocked_until e
                 from phys join reservations r on r.console_id=phys.id
                 where r.status = any(%s) and not (r.status='pending_payment' and r.hold_expires_at <= %s)
                   and r.starts_at < %s and r.blocked_until > %s
               union all
               select phys.cid, 'blackout'::text, w.starts_at, w.ends_at
                 from phys join blackout_windows w on w.console_id=phys.id
                 where w.status='active' and w.starts_at < %s and w.ends_at > %s
               union all
               select phys.cid, 'other'::text, greatest(s.contract_starts_at, %s), s.contract_ends_at
                 from phys join game_sessions s on s.console_id=phys.id
                 where s.status in ('ready','active') and s.contract_ends_at > %s
               union all
               select phys.cid, 'other'::text, %s::timestamptz, %s::timestamptz + (p.attempt_until-clock_timestamp())
                 from phys join console_preparations p on p.console_id=phys.id
                 where p.attempt_until>clock_timestamp()""",
            (ids, list(scheduling.OCCUPYING), n, b, a, b, a, n, a, n, n)).fetchall()
        busy = defaultdict(list)
        blackouts = defaultdict(list)
        for r in rows:
            span = (r['s'], r['e'])
            busy[r['cid']].append(span)
            if r['kind'] == 'blackout':
                blackouts[r['cid']].append(span)
        return busy, blackouts

    def _agent_busy(self, ids: list, a: datetime, b: datetime) -> dict:
        """`agent_capacity.runtime_busy` de todos os consoles: 2-3 consultas em vez de 4 por console."""
        conn = self._conn
        agents = self._agents(ids)
        if not agents:
            return {}
        prep = maintenance.preparation_margin(self.settings())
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
