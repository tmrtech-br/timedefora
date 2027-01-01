"""Testes unitários do BUG-0093: pool configurável/log, cache de disponibilidade e tx() curto."""
import logging
import uuid
import pytest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from app import turn
from app.config import Settings, settings
from app.core import db, timeutil
from app.routers import play
from app.services import scheduling
from app.services import catalog


@pytest.mark.parametrize('setup,bonus,operating,busy_offsets', [
    (0, 0, 0, []), (5, 15, 0, [(20, 45), (70, 90)]),
    (10, 30, 25, [(0, 40)]), (0, 0, 0, [(0, 180)]),
])
def test_longest_free_matches_db_search(monkeypatch, setup, bonus, operating, busy_offsets):
    base = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    console = {'operating_starts_at': base + timedelta(minutes=operating),
               'operating_ends_at': base + timedelta(minutes=120)}
    window = {'starts_at': base, 'ends_at': base + timedelta(minutes=120)}
    busy = [(base + timedelta(minutes=a), base + timedelta(minutes=b)) for a, b in busy_offsets]

    class Conn:
        def execute(self, *a):
            return self

        def fetchone(self):
            return console

    monkeypatch.setattr(scheduling, '_busy', lambda conn, cid, a, b, exclude=None: [
        (s, e) for s, e in busy if s < b and e > a
    ])
    monkeypatch.setattr(scheduling, '_hours', lambda *a: [])
    extra = timedelta(seconds=bonus)
    expected = scheduling._longest_free(Conn(), 'console', window, setup, base, 120, extra=extra)
    assert scheduling._longest_free_from_data(console, window, setup, base, 120, [], busy, extra=extra) == expected


def test_heartbeat_pool_size_and_close_are_independent(monkeypatch):
    created = []

    class Pool:
        closed = False

        def __init__(self, dsn, **kw):
            self.kw = kw
            created.append(self)

        def close(self):
            self.closed = True

    monkeypatch.setenv('DB_POOL_MAX_SIZE', '10')
    monkeypatch.setenv('DB_HEARTBEAT_POOL_MAX_SIZE', '2')
    monkeypatch.setattr(db, 'settings', Settings())
    monkeypatch.setattr(db, '_pool', None)
    monkeypatch.setattr(db, '_heartbeat_pool', None)
    monkeypatch.setattr(db, 'ConnectionPool', Pool)
    assert db.get_pool().kw['max_size'] == 10
    assert db.get_heartbeat_pool().kw['max_size'] == 2
    assert db.get_heartbeat_pool() is created[1]
    assert len(created) == 2
    db.close_pool()
    assert all(p.closed for p in created)


def test_game_detail_serializes_after_tx_and_loads_settings_once(monkeypatch):
    from app.routers import catalog as routes
    active, reads = [False], []
    game = dict(id='game', description='desc', age_rating='L', requirements='', trailer_url=None,
                trailer_licensed=False, min_minutes=10, max_minutes=120,
                commercial_license_status='authorized', stream_rights_allowed=True)

    @contextmanager
    def transaction():
        active[0] = True
        try:
            yield object()
        finally:
            active[0] = False

    def settings(conn):
        reads.append(1)
        return {'catalog_ratings_enabled': False, 'booking_rate_cents_per_minute': 0}

    def serialize(value):
        assert not active[0]
        return value

    monkeypatch.setattr(routes, 'tx', transaction)
    monkeypatch.setattr(routes, 'get_settings', settings)
    monkeypatch.setattr(routes, 'disabled_platforms', lambda *a: [])
    monkeypatch.setattr(routes, 'one', lambda conn, sql, params=None: game if 'select * from games' in sql else None)
    monkeypatch.setattr(routes, 'jsonable', serialize)
    monkeypatch.setattr(catalog, 'card', lambda *a, **kw: {'id': 'game'})
    monkeypatch.setattr(scheduling, 'offered_minutes', lambda *a: [])
    monkeypatch.setattr(scheduling, 'availability_summary', lambda *a, **kw: {'consoles': []})
    monkeypatch.setattr(routes.game_offerings, 'offer_cache_key', lambda conn, gid: ())
    result = routes._game_detail('game', None, None)
    assert len(reads) == 1
    assert result['availability'] == {'consoles': []}
    assert result['cancellation_policy'] is None
    assert result['public_stream'] is None


def test_catalog_queue_counts_are_batched(monkeypatch):
    consoles = [{'id': uuid.uuid4(), 'owner_user_id': None} for _ in range(4)]
    monkeypatch.setattr(scheduling, 'eligible_consoles', lambda *a: consoles)
    monkeypatch.setattr(scheduling, 'offered_minutes', lambda *a, **k: [])
    monkeypatch.setattr(scheduling, 'game_owner_label', lambda *a: None)
    monkeypatch.setattr(catalog, 'get_settings', lambda *a: {'booking_rate_cents_per_minute': 0})

    class Conn:
        queries = 0

        def execute(self, query, params):
            self.queries += 1
            return self

        def fetchone(self):
            return {'waiting': 2, 'playing': 1}

    conn = Conn()
    out = catalog.game_live(conn, {'id': 'game', 'status': 'published', 'deleted_at': None}, ratings_enabled=False)
    assert conn.queries == 1
    assert out == dict(status='unavailable', status_label='Indisponível', queue_size=3,
                       estimated_wait_minutes=None, next_start_at=None, starting_price_cents=None, price_per_minute_cents=None,
                       owner_label=None, rating=None, rating_count=None)


@pytest.mark.parametrize('size', [1, 200])
def test_reservations_fixed_query_count_and_serialization_outside_tx(monkeypatch, size):
    active = [False]
    queries = []
    rows = [dict.fromkeys(play._RESERVATION_FIELDS) | {
        'id': str(i), '_game_title': 'Game', '_game_slug': 'game', '_game_cover_url': None,
        '_console_name': 'Console',
    } for i in range(size)]

    @contextmanager
    def transaction():
        active[0] = True
        try:
            yield object()
        finally:
            active[0] = False

    def read(conn, query, params):
        assert active[0]
        queries.append(query)
        return rows if 'from reservations r' in query else []

    build = play._build_reservation_view

    def serialize(*args):
        assert not active[0]
        return build(*args)

    monkeypatch.setattr(play, 'tx', transaction)
    monkeypatch.setattr(play, 'all_', read)
    monkeypatch.setattr(play, '_build_reservation_view', serialize)
    from types import SimpleNamespace
    result = play.my_reservations(SimpleNamespace(user_id='user'), scope='upcoming')
    assert len(queries) == 5
    assert "r.status in ('pending_payment','confirmed','active','needs_resolution')" in queries[0]
    assert result == [dict.fromkeys(play._RESERVATION_FIELDS) | {
        'id': str(i), 'game': {'title': 'Game', 'slug': 'game', 'cover_url': None},
        'console_name': 'Console', 'queue': None, 'session': None, 'payment': None,
        'cancellation_request': None, 'server_time': result[0]['server_time'],
    } for i in range(size)]


def test_heartbeat_uses_reserved_pool(monkeypatch):
    pools = []

    class Pool:
        max_size = 2

        @contextmanager
        def connection(self):
            pools.append('heartbeat')
            yield Conn()

    class Conn:
        def execute(self, *a):
            pass

        @contextmanager
        def transaction(self):
            yield

    monkeypatch.setattr(db, 'get_heartbeat_pool', lambda: Pool(), raising=False)
    monkeypatch.setattr(db, 'get_pool', lambda: (_ for _ in ()).throw(AssertionError('site pool exhausted')))
    monkeypatch.setattr(play, 'one', lambda *a: {'id': 'agent', 'max_simultaneous_consoles': 4})
    assert play.agent_heartbeat(play.HeartbeatIn(), 'Bearer synthetic')['ok'] is True
    assert pools == ['heartbeat']


def test_catalog_cards_cache_queries_format_and_expiration(monkeypatch):
    catalog.clear_card_cache()
    monkeypatch.setattr(catalog.game_offerings, 'offer_cache_key', lambda conn, gid: ())
    mono = [100.0]
    monkeypatch.setattr(catalog.time, 'monotonic', lambda: mono[0])
    calls = []
    monkeypatch.setattr(catalog, 'game_live', lambda *a, **kw: calls.append('live') or {'status': 'available'})
    monkeypatch.setattr(catalog, 'platform_labels', lambda *a: calls.append('platform') or [{'code': 'ps5', 'name': 'PS5', 'family': 'ps'}])
    monkeypatch.setattr(catalog, 'genre_labels', lambda *a: calls.append('genre') or ['Ação'])
    g = dict(id='game', slug='game', title='Game', cover_url=None, banner_url=None,
             short_description='desc', release_date=None, is_demo=False)
    expected = dict(id='game', slug='game', title='Game', cover_url=None, banner_url=None,
                    short_description='desc', release_date=None, is_demo=False, status='available',
                    platforms=[{'code': 'ps5', 'name': 'PS5', 'family': 'ps'}], genres=['Ação'], coming_soon=False)
    assert catalog.card(None, g) == expected
    got = catalog.card(None, g)
    assert got == expected
    assert len(calls) == 3
    got['genres'].append('mutated')
    assert catalog.card(None, g) == expected
    mono[0] += 6
    assert catalog.card(None, g) == expected
    assert len(calls) == 6
    catalog.card(None, g, owner_filter='another')
    assert len(calls) == 9
    catalog.clear_card_cache()


def test_db_pool_max_size_default_and_env(monkeypatch):
    monkeypatch.delenv('DB_POOL_MAX_SIZE', raising=False)
    assert Settings().db_pool_max_size == 10

    monkeypatch.setenv('DB_POOL_MAX_SIZE', '25')
    custom = Settings()
    assert custom.db_pool_max_size == 25

    captured = {}

    class FakePool:
        def __init__(self, dsn, **kw):
            captured['dsn'] = dsn
            captured['kw'] = kw

        def close(self):
            pass

    monkeypatch.setattr(db, '_pool', None)
    monkeypatch.setattr(db, 'settings', custom)
    monkeypatch.setattr(db, 'ConnectionPool', FakePool)
    pool = db.get_pool()
    assert isinstance(pool, FakePool)
    assert captured['kw']['max_size'] == 25
    db.close_pool()


def test_db_tx_logs_pool_wait_and_failure(monkeypatch, caplog):
    class FakeConn:
        def execute(self, *args, **kwargs):
            return None

        @contextmanager
        def transaction(self):
            yield

    class FakePool:
        max_size = 10

        @contextmanager
        def connection(self):
            yield FakeConn()

    ticks = iter([10.0, 10.25])
    # Os relógios simulados cobrem só a espera do pool; o vigia de transação lenta (card 401) tem teste próprio.
    monkeypatch.setattr(db.settings, 'db_tx_slow_log_seconds', 0)
    monkeypatch.setattr(db, 'get_pool', lambda: FakePool())
    monkeypatch.setattr(db.time, 'monotonic', lambda: next(ticks))

    with caplog.at_level(logging.WARNING, logger=db.log.name):
        with db.tx():
            pass
    assert any('Espera no pool de conexões' in rec.message for rec in caplog.records)

    class FailingPool:
        max_size = 10

        @contextmanager
        def connection(self):
            raise TimeoutError('pool exhausted')
            yield  # pragma: no cover

    caplog.clear()
    ticks_err = iter([20.0, 20.5])
    monkeypatch.setattr(db, 'get_pool', lambda: FailingPool())
    monkeypatch.setattr(db.time, 'monotonic', lambda: next(ticks_err))
    with caplog.at_level(logging.WARNING, logger=db.log.name):
        try:
            with db.tx():
                pass
        except TimeoutError:
            pass
    assert any('Falha ao obter conexão do pool' in rec.message for rec in caplog.records)


def test_availability_cache_isolation_and_expiration(monkeypatch):
    scheduling.clear_availability_cache()
    monkeypatch.setattr(scheduling.agent_capacity, 'runtime_busy', lambda *args: [])
    base = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    now = [base]
    mono = [100.0]
    monkeypatch.setattr(timeutil, 'now', lambda: now[0])
    monkeypatch.setattr(scheduling.time, 'monotonic', lambda: mono[0])

    game_id = uuid.uuid4()
    console_id = uuid.uuid4()
    game = {'id': game_id, 'title': 'Jogo Teste', 'min_minutes': 10, 'max_minutes': 120}
    offers = [{'minutes': 30, 'price_cents': 5000, 'promo': False}]

    monkeypatch.setattr(scheduling, 'get_settings', lambda conn: {
        'queue_lead_minutes': 0,
        'setup_minutes': 0,
        'join_bonus_seconds': 0,
        'booking_horizon_days': 1,
        'scheduled_lead_minutes': 15,
        'booking_rate_cents_per_minute': 0,
    })
    monkeypatch.setattr(scheduling, 'eligible_consoles', lambda conn, gid: [{
        'id': console_id,
        'code': 'PS5-01',
        'name': 'PS5 01',
        'platform_id': uuid.uuid4(),
        'owner_user_id': None,
        'operating_starts_at': None,
        'operating_ends_at': None,
        'owner_username': None,
    }])
    busy_calls = []
    monkeypatch.setattr(scheduling, '_busy', lambda conn, cid, a, b, **kwargs: busy_calls.append(cid) or [])
    monkeypatch.setattr(scheduling, 'resolve_package', lambda *a, **kw: {'id': uuid.uuid4(), 'price_cents': 5000})

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def fetchall(self):
            return self._rows

    class CountingConn:
        def __init__(self):
            self.queries = 0

        def execute(self, sql, params=None):
            self.queries += 1
            if 'assignment_version' in sql:
                return FakeResult([{'id': 'assignment', 'game_id': game_id, 'assignment_version': '1',
                                    'console_version': '1', 'config_version': '1'}])
            if 'console_game_assignments' in sql:
                return FakeResult([{
                    'console_id': console_id,
                    'starts_at': base,
                    'ends_at': base + timedelta(hours=2),
                }])
            if 'console_operating_hours' in sql:
                return FakeResult([])
            if 'from reservations r join users u' in sql:
                return FakeResult([
                    {
                        'console_id': console_id,
                        'id': uuid.uuid4(),
                        'user_id': 'user-a',
                        'game_id': game_id,
                        'starts_at': base,
                        'ends_at': base + timedelta(minutes=30),
                        'minutes': 30,
                        'username': 'Alice',
                        'playing': True,
                    },
                    {
                        'console_id': console_id,
                        'id': uuid.uuid4(),
                        'user_id': 'user-b',
                        'game_id': game_id,
                        'starts_at': base + timedelta(minutes=30),
                        'ends_at': base + timedelta(minutes=60),
                        'minutes': 30,
                        'username': 'Bob',
                        'playing': False,
                    },
                ])
            return FakeResult([])

    conn = CountingConn()
    res_a = scheduling.availability_summary(conn, game, offers=offers, viewer_id='user-a')
    first_queries = conn.queries
    assert first_queries > 0
    assert first_queries == 4  # versão dos vínculos, janelas, horários e fila, todos em lote
    assert busy_calls == [console_id]  # reaproveitado na busca e nos pacotes
    assert [q['is_me'] for q in res_a['consoles'][0]['queue']] == [True, False]
    assert all('user_id' not in q for q in res_a['consoles'][0]['queue'])

    # Cache revalida vínculos em uma consulta sem recalcular disponibilidade nem vazar is_me.
    res_b = scheduling.availability_summary(conn, game, offers=offers, viewer_id='user-b')
    assert conn.queries == first_queries + 1
    assert [q['is_me'] for q in res_b['consoles'][0]['queue']] == [False, True]

    res_anon = scheduling.availability_summary(conn, game, offers=offers, viewer_id=None)
    assert conn.queries == first_queries + 2
    assert [q['is_me'] for q in res_anon['consoles'][0]['queue']] == [False, False]

    # Após 5 segundos, o cache expira e consulta o banco novamente
    mono[0] += 6.0
    now[0] = base + timedelta(seconds=6)
    scheduling.availability_summary(conn, game, offers=offers, viewer_id='user-a')
    assert conn.queries == first_queries * 2 + 2
    # Mudanças nos limites do jogo não podem reutilizar um cálculo com outro teto.
    game['max_minutes'] = 10
    changed = scheduling.availability_summary(conn, game, offers=offers, viewer_id='user-a')
    assert changed['consoles'][0]['last_free_minutes'] == 10
    scheduling.clear_availability_cache()


def test_session_webrtc_config_releases_tx_before_fetch_servers(monkeypatch):
    in_tx = {'active': False}
    fetch_inside_tx = {'value': None}

    @contextmanager
    def fake_tx():
        in_tx['active'] = True
        try:
            yield object()
        finally:
            in_tx['active'] = False

    monkeypatch.setattr(play, 'tx', fake_tx)
    monkeypatch.setattr(play.sessions, '_token_session', lambda conn, sid, tok, recovery=True: None)
    monkeypatch.setattr(play, 'one', lambda conn, sql, params=None: {
        'user_id': 'u1',
        'contract_ends_at': datetime(2026, 12, 2, 11, 0, tzinfo=timezone.utc),
    })
    monkeypatch.setattr(play.turn, 'prepare_configuration', lambda conn, sid, session, now=None: True)

    def fake_fetch():
        fetch_inside_tx['value'] = in_tx['active']
        return [{'urls': ['turn:example.invalid:3478'], 'username': 'u', 'credential': 'p'}]

    monkeypatch.setattr(play.turn, 'fetch_servers', fake_fetch)
    monkeypatch.setattr(play.turn, 'reserve_budget', lambda *a, **kw: True)
    monkeypatch.setattr(play.turn, 'build_configuration_payload', lambda sid, servers, now=None: {'ice_servers': servers})

    from fastapi import Response
    resp = Response()
    out = play.session_webrtc_config(uuid.uuid4(), resp, x_input_token='tok')
    assert fetch_inside_tx['value'] is False
    assert out['ice_servers'][0]['username'] == 'u'
