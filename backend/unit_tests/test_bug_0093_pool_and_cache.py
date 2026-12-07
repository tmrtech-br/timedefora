"""Testes unitários do BUG-0093: pool configurável/log, cache de disponibilidade e tx() curto."""
import logging
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from app import turn
from app.config import Settings, settings
from app.core import db, timeutil
from app.routers import play
from app.services import scheduling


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
    monkeypatch.setattr(scheduling, '_busy', lambda conn, cid, a, b: [])
    monkeypatch.setattr(scheduling, 'resolve_package', lambda *a, **kw: {'id': uuid.uuid4(), 'price_cents': 5000})

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

    class CountingConn:
        def __init__(self):
            self.queries = 0

        def execute(self, sql, params=None):
            self.queries += 1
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
    assert [q['is_me'] for q in res_a['consoles'][0]['queue']] == [True, False]
    assert all('user_id' not in q for q in res_a['consoles'][0]['queue'])

    # Segundo usuário dentro da janela de 5s usa cache (0 consultas extras) sem vazar is_me
    res_b = scheduling.availability_summary(conn, game, offers=offers, viewer_id='user-b')
    assert conn.queries == first_queries
    assert [q['is_me'] for q in res_b['consoles'][0]['queue']] == [False, True]

    res_anon = scheduling.availability_summary(conn, game, offers=offers, viewer_id=None)
    assert conn.queries == first_queries
    assert [q['is_me'] for q in res_anon['consoles'][0]['queue']] == [False, False]

    # Após 5 segundos, o cache expira e consulta o banco novamente
    mono[0] += 6.0
    now[0] = base + timedelta(seconds=6)
    scheduling.availability_summary(conn, game, offers=offers, viewer_id='user-a')
    assert conn.queries == first_queries * 2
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
