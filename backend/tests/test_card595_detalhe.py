"""Card 595: ressalvas do PR 843. O detalhe inteiro tem de ser igual ao montado jogo a jogo, sem lote."""
import json
import random
from contextlib import contextmanager
from datetime import time, timedelta
from types import SimpleNamespace

import psycopg

from app.core import db_egress, timeutil
from app.core.db import all_, insert, one, tx
from app.routers import catalog as router
from app.services import catalog, game_offerings, scheduling
from app.services.catalog_batch import LiveBatch, _pipeline_fetchall
from conftest import at, make_user
from test_card590_disponibilidade import _Rollback, _random_scenario, _setting, _try


class _GameByGame:
    """Referência: o caminho antigo, uma consulta por console e por pacote."""

    used = False

    def __init__(self, conn, games, **_):
        self.conn = conn

    def lazy_labels(self):
        return None

    def consoles(self, game_id):
        return scheduling.eligible_consoles(self.conn, game_id)

    def offers(self, game, consoles):
        return scheduling.offered_minutes(conn=self.conn, game=game, consoles=consoles)


def _side_reads_one_by_one(conn, g, p, *, ratings_enabled, want_stream):
    """Referência escrita à parte das consultas do código: uma leitura por vez, como antes do card 590."""
    n = timeutil.now()
    ratings = catalog.ratings_by_game_owner(conn, [g['id']]) if ratings_enabled else {}
    stream = one(conn, """select provider, channel_name, external_url, status from streaming_channels
        where status<>'disabled' and (game_id=%s or console_id in (select console_id from console_game_assignments
        where game_id=%s and status='active' and starts_at <= %s and ends_at > %s))
        order by (status='live') desc limit 1""", (g['id'], g['id'], n, n)) if want_stream else None
    favorite = bool(p and one(conn, 'select 1 from favorites where user_id=%s and game_id=%s', (p.user_id, g['id'])))
    policy = one(conn, "select title, body, version from policy_documents where kind='cancellation' and is_current")
    accepted = bool(p and one(conn, """select 1 from policy_acceptances a, policy_documents d where d.id=a.policy_id
        and a.user_id=%s and d.kind='cancellation' and d.is_current limit 1""", (p.user_id,)))
    return ratings, game_offerings.offer_cache_key(conn, g['id']), stream, favorite, policy, accepted


def _clear():
    catalog.clear_card_cache()
    scheduling.clear_availability_cache()


def _detail(monkeypatch, conn, slug, date, principal, *, reference):
    @contextmanager
    def same_tx(*a, **kw):
        yield conn          # o cenário fica na transação do teste e é desfeito no fim

    with monkeypatch.context() as m:
        m.setattr(router, 'tx', same_tx)
        if reference:
            card, summary = catalog.card, scheduling.availability_summary
            m.setattr(router, 'LiveBatch', _GameByGame)
            m.setattr(router, '_detail_side_reads', _side_reads_one_by_one)
            m.setattr(catalog, 'card', lambda c, g, **kw: card(c, g, **{k: v for k, v in kw.items()
                                                                         if k not in ('labels', 'batch')}))
            m.setattr(scheduling, 'availability_summary', lambda *a, **kw: summary(*a, **{**kw, 'batch': None}))
        return json.dumps(router._game_detail(slug, date, principal), default=str)


def test_detalhe_inteiro_identico_ao_montado_sem_lote(world, freeze, monkeypatch):
    freeze(at(2, 7))
    users = [make_user(f'eq595_{i}')['id'] for i in range(3)]
    seen = {'consoles': 0, 'packages': 0, 'favorite': 0, 'stream': 0, 'cached_card': 0}
    for seed in range(60):
        try:
            with tx() as conn:
                rnd = random.Random(seed)
                _random_scenario(conn, rnd, world, users)
                _setting(conn, 'public_streams_enabled', rnd.random() < 0.8)
                if rnd.random() < 0.6:
                    conn.execute('update games set stream_rights_allowed=true where id=%s', (world['game']['id'],))
                    _try(conn, 'streaming_channels', {'game_id': world['game']['id'], 'provider': 'twitch',
                                                      'channel_name': 'canal', 'status': 'live'})
                if rnd.random() < 0.5:
                    _try(conn, 'favorites', {'user_id': users[0], 'game_id': world['game']['id']})
                viewer = rnd.choice([None, users[0], users[1]])
                principal = SimpleNamespace(user_id=viewer) if viewer else None
                date = rnd.choice([None, at(2, 7).date(), at(3, 7).date()])

                _clear()
                expected = _detail(monkeypatch, conn, 'gta-vi', date, principal, reference=True)
                _clear()
                got = _detail(monkeypatch, conn, 'gta-vi', date, principal, reference=False)
                assert got == expected, f'frio, seed={seed}'
                # Card em cache e disponibilidade fria (troca de data).
                scheduling.clear_availability_cache()
                again = _detail(monkeypatch, conn, 'gta-vi', date, principal, reference=False)
                assert again == expected, f'card em cache, seed={seed}'

                data = json.loads(got)
                seen['consoles'] += bool(data['availability']['consoles'])
                seen['packages'] += bool(data['packages'])
                seen['favorite'] += data['is_favorite']
                seen['stream'] += bool(data['public_stream'])
                raise _Rollback
        except _Rollback:
            pass
    assert seen['consoles'] > 20 and seen['packages'] > 20 and seen['favorite'] > 3 and seen['stream'] > 10, seen


def test_card_em_cache_consulta_os_consoles_uma_vez(world, freeze, monkeypatch):
    freeze(at(2, 7))
    calls = []
    original = scheduling.eligible_consoles
    monkeypatch.setattr(scheduling, 'eligible_consoles', lambda *a, **kw: (calls.append(1), original(*a, **kw))[1])
    _clear()
    router._game_detail('gta-vi', None, None)
    scheduling.clear_availability_cache()
    calls.clear()

    router._game_detail('gta-vi', at(3, 7).date(), None)

    assert len(calls) == 1


def test_preco_por_pacote_em_memoria_igual_ao_sql(world, freeze):
    """`LiveBatch.resolve_package` repete em memória a regra de `scheduling.resolve_package`."""
    freeze(at(2, 7))
    users = [make_user(f'pk595_{i}')['id'] for i in range(2)]
    compared = priced = 0
    for seed in range(40):
        try:
            with tx() as conn:
                rnd = random.Random(seed)
                _random_scenario(conn, rnd, world, users)
                conn.execute('delete from price_packages where id in (select id from price_packages p where not exists '
                             '(select 1 from reservations r where r.package_id=p.id))')
                for i in range(14):
                    band = rnd.choice([None, (time(4), time(10)), (time(10), time(23, 59))])
                    _try(conn, 'price_packages', {
                        'name': f'p{i}', 'minutes': rnd.choice([30, 60]), 'price_cents': rnd.choice([500, 900, 900]),
                        'game_id': rnd.choice([None, world['game']['id']]),
                        'console_id': rnd.choice([None, None, world['console']['id']]),
                        'platform_id': rnd.choice([None, world['platform']['id']]),
                        'valid_from': rnd.choice([None, at(2, 9)]), 'valid_until': rnd.choice([None, at(2, 12)]),
                        'local_start_time': band[0] if band else None, 'local_end_time': band[1] if band else None,
                        'active': rnd.random() < 0.9,
                    })
                game = all_(conn, "select * from games where slug='gta-vi'")[0]
                batch = LiveBatch(conn, [game], include_detail=True)
                for console in all_(conn, 'select id, platform_id from consoles order by code'):
                    for minutes in (5, 30, 60):
                        for moment in (at(2, 7), at(2, 9), at(2, 10), at(2, 12), at(2, 23), at(3, 4)):
                            args = (game, console['id'], console['platform_id'], minutes, moment)
                            sql = scheduling.resolve_package(conn, *args, check_rate=False)
                            memory = batch.resolve_package(*args)
                            assert (sql and sql['price_cents']) == (memory and memory['price_cents']), (seed, args[1:])
                            compared += 1
                            priced += bool(sql)
                raise _Rollback
        except _Rollback:
            pass
    assert compared > 500 and priced > 100, (compared, priced)


def test_metrica_de_egress_enxerga_o_pipeline(world, monkeypatch):
    records = []
    specs = [('select generate_series(1,%s)', (500,))] * 2
    with tx() as conn:
        monkeypatch.setattr(db_egress, 'enabled', lambda: True)
        monkeypatch.setattr(db_egress, '_record', lambda counters, site: records.append(counters))
        rows = _pipeline_fetchall(conn, specs)
        monkeypatch.undo()

    assert [len(r) for r in rows] == [500, 500]
    assert sum(r.rows_received for r in records) == 1000
    assert sum(r.calls for r in records) == 2
    assert sum(r.command_cycles for r in records) == 1     # uma ida à rede
    assert sum(r.errors for r in records) == 0


def test_detalhe_sem_pipeline_igual_ao_com_pipeline(world, freeze, monkeypatch):
    """O router tem um ramo para conexão sem pipeline: os dois precisam responder o mesmo."""
    freeze(at(2, 7))
    user = make_user('ramo595')['id']
    with tx() as conn:
        conn.execute('update games set stream_rights_allowed=true where id=%s', (world['game']['id'],))
        insert(conn, 'streaming_channels', {'game_id': world['game']['id'], 'provider': 'twitch',
                                            'channel_name': 'canal', 'status': 'live'})
        insert(conn, 'favorites', {'user_id': user, 'game_id': world['game']['id']})
    principal = SimpleNamespace(user_id=user)
    _clear()
    expected = router._game_detail('gta-vi', None, principal)
    _clear()
    monkeypatch.setattr(psycopg.Pipeline, 'is_supported', classmethod(lambda cls: False))

    assert router._game_detail('gta-vi', None, principal) == expected
    assert expected['is_favorite'] and expected['public_stream']

