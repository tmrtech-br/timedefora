"""MEL-0054: integração PostgreSQL. Rodar somente em banco descartável autorizado."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import psycopg
import pytest

from app.core.db import insert, one, tx
from app.services import scheduling
from conftest import TEST_DB, at, login, make_user, reserve
from test_physical_console import sibling, book


def another_game(w):
    with tx() as conn:
        game = insert(conn, 'games', {'slug': 'outro-jogo', 'title': 'Outro jogo', 'status': 'published',
                                      'is_demo': True, 'min_minutes': 10, 'max_minutes': 120})
        insert(conn, 'game_platforms', {'game_id': game['id'], 'platform_id': w['console']['platform_id']})
        assignment = insert(conn, 'console_game_assignments', {'console_id': w['console']['id'], 'game_id': game['id'],
                                                                'starts_at': at(2, 8), 'ends_at': at(2, 10)})
    return {**w, 'game': game, 'assignment': assignment}


def test_distinct_games_share_offer_window_but_same_game_cannot(world):
    another_game(world)
    with tx() as conn, pytest.raises(psycopg.errors.ExclusionViolation):
        insert(conn, 'console_game_assignments', {'console_id': world['console']['id'], 'game_id': world['game']['id'],
                                                  'starts_at': at(2, 8, 10), 'ends_at': at(2, 9)})


@pytest.mark.parametrize('identity', ['same_console', 'alias', 'distinct'])
@pytest.mark.parametrize('isolation', [psycopg.IsolationLevel.READ_COMMITTED, psycopg.IsolationLevel.REPEATABLE_READ])
def test_concurrent_distinct_games_database(world, identity, isolation):
    other = another_game(world if identity == 'same_console' else sibling(world, identity == 'alias'))
    users = [make_user('racerfirst'), make_user('racersecond')]
    barrier = Barrier(2)
    def attempt(item):
        index, w = item
        try:
            with psycopg.connect(TEST_DB) as conn:
                conn.isolation_level = isolation
                conn.execute('set local statement_timeout=5000')
                barrier.wait(timeout=5)
                conn.execute('''insert into reservations(code,user_id,game_id,console_id,assignment_id,mode,minutes,
                    starts_at,ends_at,blocked_until,hold_expires_at,price_cents,total_cents)
                    values(%s,%s,%s,%s,%s,'scheduled',30,%s,%s,%s,%s,3000,3000)''',
                    (f'RACE-{index}', users[index]['id'], w['game']['id'], w['console']['id'], w['assignment']['id'],
                     at(2, 8), at(2, 8, 30), at(2, 8, 30), at(2, 7, 10)))
            return 'ok'
        except (psycopg.errors.ExclusionViolation, psycopg.errors.SerializationFailure):
            return 'conflict'
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(attempt, enumerate([world, other]))) == (['ok', 'ok'] if identity == 'distinct' else ['conflict', 'ok'])


def test_exact_blocked_until_distinct_games(world):
    other = another_game(world)
    a, b = login(make_user('first')), login(make_user('second'))
    assert book(a, world).status_code == 201
    assert book(b, other, at(2, 8, 30)).status_code == 201


@pytest.mark.parametrize('offset', [-1, 0, 1])
def test_hold_boundary_distinct_games(world, freeze, offset):
    other = another_game(world)
    a, b = login(make_user('first')), login(make_user('second'))
    first = book(a, world).json()
    with tx() as conn:
        expiry = one(conn, 'select hold_expires_at from reservations where id=%s', (first['id'],))['hold_expires_at']
    freeze(expiry + timedelta(seconds=offset))
    second = book(b, other)
    assert second.status_code == (409 if offset < 0 else 201)
    if offset >= 0:
        # Callback atrasado, mesmo com aprovação anterior ao vencimento, não toma o novo hold.
        with tx() as conn:
            assert scheduling.confirm_reservation(conn, first['id'], 'late', expiry-timedelta(seconds=1)) == 'needs_resolution'


def legacy(world):
    other = another_game(sibling(world, False))
    a, b = login(make_user('first')), login(make_user('second'))
    first, second = book(a, world).json(), book(b, other).json()
    # Ordem inequívoca mesmo quando o relógio de teste está congelado.
    with tx() as conn:
        conn.execute("update reservations set created_at=created_at-interval '1 second' where id=%s", (first['id'],))
    return other, first, second


@pytest.mark.parametrize('paid_first', [True, False])
def test_legacy_paid_wins_otherwise_first_created(world, paid_first):
    other, first, second = legacy(world)
    with tx() as conn:
        if paid_first:
            assert scheduling.confirm_reservation(conn, second['id'], 'test') == 'confirmed'
        conn.execute('update consoles set physical_device_id=%s where id=%s',
                     (world['console']['physical_device_id'], other['console']['id']))
    winner, loser = (second, first) if paid_first else (first, second)
    # O perdedor não é cancelado ao associar e não consegue iniciar checkout.
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (loser['id'],))['status'] == 'pending_payment'
        assert scheduling.confirm_reservation(conn, loser['id'], 'test') == 'needs_resolution'
        assert scheduling.confirm_reservation(conn, winner['id'], 'test') == 'confirmed'


def test_legacy_concurrent_preparation_has_single_winner(world, freeze):
    other, first, second = legacy(world)
    with tx() as conn:
        for r in [first, second]:
            assert scheduling.confirm_reservation(conn, r['id'], 'test') == 'confirmed'
        conn.execute('update consoles set physical_device_id=%s where id=%s',
                     (world['console']['physical_device_id'], other['console']['id']))
        for w, r in [(world, first), (other, second)]:
            insert(conn, 'console_preparations', {'console_id': w['console']['id'], 'reservation_id': r['id']})
    freeze(at(2, 8))
    barrier = Barrier(2)
    def claim(r):
        try:
            with psycopg.connect(TEST_DB) as conn:
                barrier.wait(timeout=5)
                conn.execute('set local statement_timeout=5000')
                conn.execute("update console_preparations set attempt_until=clock_timestamp()+interval '30 seconds' where reservation_id=%s", (r['id'],))
            return 'ok'
        except psycopg.errors.ExclusionViolation:
            return 'conflict'
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(claim, [first, second])) == ['ok', 'conflict']


def test_database_confirmation_cannot_bypass_legacy_priority(world):
    other, first, second = legacy(world)
    with tx() as conn:
        conn.execute('update consoles set physical_device_id=%s where id=%s',
                     (world['console']['physical_device_id'], other['console']['id']))
    with tx() as conn, pytest.raises(psycopg.errors.ExclusionViolation):
        conn.execute("update reservations set status='confirmed' where id=%s", (second['id'],))


def test_migration_is_idempotent_and_preserves_legacy_reservations(world):
    from pathlib import Path
    other, first, second = legacy(world)
    migration = (Path(__file__).parents[1] / 'migrations/074_multi_game_physical_booking.sql').read_text(encoding='utf-8')
    with tx() as conn, conn.transaction(force_rollback=True):
        conn.execute('update consoles set physical_device_id=%s where id=%s',
                     (world['console']['physical_device_id'], other['console']['id']))
        before = conn.execute('select id,status,starts_at,blocked_until from reservations order by id').fetchall()
        conn.execute(migration)
        conn.execute(migration)
        assert conn.execute('select id,status,starts_at,blocked_until from reservations order by id').fetchall() == before

# R3: fixtures confirm paid states while devices are independent, then restore legacy identity.
def paid_legacy(world, state='confirmed'):
    other, first, second = legacy(world)
    with tx() as conn:
        for r in (first, second):
            assert scheduling.confirm_reservation(conn, r['id'], 'legacy_fixture') == 'confirmed'
        if state != 'confirmed':
            conn.execute('update reservations set status=%s where id=%s', (state, second['id']))
        conn.execute('update consoles set physical_device_id=%s where id=%s',
                     (world['console']['physical_device_id'], other['console']['id']))
    return other, first, second


@pytest.mark.parametrize('state', ['confirmed', 'active', 'completed'])
@pytest.mark.parametrize('blocker', ['paid_reservation', 'preparation', 'session'])
def test_repeated_confirmation_preserves_paid_legacy_and_creates_no_resolution(world, freeze, state, blocker):
    from app.services import sessions
    other, first, second = paid_legacy(world, state)
    freeze(at(2, 8))
    with tx() as conn:
        if blocker == 'preparation':
            insert(conn, 'console_preparations', {'console_id': world['console']['id'],
                'reservation_id': first['id'], 'attempt_until': at(2, 8)+timedelta(seconds=30)})
        elif blocker == 'session':
            sessions.prepare_session(conn, one(conn, 'select * from reservations where id=%s', (first['id'],)))
        assert not scheduling.physical_slot_available(conn, second['id'])
        before = conn.execute('select * from reservations order by id').fetchall()
        side_effects_sql = '''select (select count(*) from audit_logs) audits,
            (select count(*) from notifications) notifications, (select count(*) from refunds) refunds,
            (select count(*) from game_sessions) sessions, (select count(*) from console_preparations) preparations'''
        effects = one(conn, side_effects_sql)
        for _ in range(2):
            assert scheduling.confirm_reservation(conn, second['id'], 'repeated_webhook') == state
        assert conn.execute('select * from reservations order by id').fetchall() == before
        assert one(conn, side_effects_sql) == effects


@pytest.mark.parametrize('state', ['confirmed', 'active'])
def test_paid_legacy_metadata_and_early_end_do_not_arbitrate(world, state):
    other, first, second = paid_legacy(world, state)
    with tx() as conn:
        assert not scheduling.physical_slot_available(conn, second['id'])
        conn.execute("update reservations set resolution_notes='Preserved legacy', mode='queue' where id=%s", (second['id'],))
        row = one(conn, 'select * from reservations where id=%s', (second['id'],))
        assert row['status'] == state and row['resolution_notes'] == 'Preserved legacy' and row['mode'] == 'queue'
        conn.execute("update reservations set ends_at=ends_at-interval '1 minute', blocked_until=blocked_until-interval '1 minute' where id=%s", (second['id'],))
        shorter = one(conn, 'select * from reservations where id=%s', (second['id'],))
        assert shorter['status'] == state
        assert shorter['ends_at'] == row['ends_at']-timedelta(minutes=1)
        assert shorter['blocked_until'] == row['blocked_until']-timedelta(minutes=1)
        # Expansions and rescheduling still validate NEW against physical occupancy.
        with pytest.raises(psycopg.errors.ExclusionViolation), conn.transaction():
            conn.execute("update reservations set ends_at=ends_at+interval '2 minutes', blocked_until=blocked_until+interval '2 minutes' where id=%s", (second['id'],))
        with pytest.raises(psycopg.errors.ExclusionViolation), conn.transaction():
            conn.execute("update reservations set starts_at=starts_at+interval '1 minute', ends_at=ends_at+interval '1 minute', blocked_until=blocked_until+interval '1 minute' where id=%s", (second['id'],))
        assert one(conn, 'select * from reservations where id=%s', (second['id'],)) == shorter


def test_confirmed_to_active_legacy_preserves_status_but_runtime_blocks_loser(world, freeze):
    from app.services import sessions
    other, first, second = paid_legacy(world)
    freeze(at(2, 8))
    with tx() as conn:
        conn.execute("update reservations set status='active' where id=%s", (second['id'],))
        loser = one(conn, 'select * from reservations where id=%s', (second['id'],))
        assert loser['status'] == 'active'
        # Even without a live competing session, the older paid reservation wins runtime.
        with pytest.raises(psycopg.errors.ExclusionViolation), conn.transaction():
            sessions.prepare_session(conn, loser)
        assert one(conn, 'select status from reservations where id=%s', (second['id'],))['status'] == 'active'
        assert one(conn, 'select count(*) n from game_sessions where reservation_id=%s', (second['id'],))['n'] == 0
        winner = sessions.prepare_session(conn, one(conn, 'select * from reservations where id=%s', (first['id'],)))
        assert winner['status'] == 'ready'
        assert one(conn, 'select status from reservations where id=%s', (first['id'],))['status'] == 'active'


def test_confirmed_to_active_without_competitor_still_starts(world, freeze):
    from app.services import sessions
    api = login(make_user('singleplayer'))
    reservation = book(api, world).json()
    with tx() as conn:
        assert scheduling.confirm_reservation(conn, reservation['id'], 'test') == 'confirmed'
        conn.execute("update reservations set status='active' where id=%s", (reservation['id'],))
    freeze(at(2, 8))
    with tx() as conn:
        session = sessions.prepare_session(conn, one(conn, 'select * from reservations where id=%s', (reservation['id'],)))
        assert session['status'] == 'ready'
        assert one(conn, 'select status from reservations where id=%s', (reservation['id'],))['status'] == 'active'
