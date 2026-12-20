"""A concorrência deve ser verificada em PostgreSQL descartável."""
from concurrent.futures import ThreadPoolExecutor, wait
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from datetime import timedelta

import pytest

from app.core.db import insert, one, tx
from app.core.errors import AppError
from app.services import payments, scheduling
from conftest import at, login, make_user, pay, reserve
from test_mel0054 import another_game
from test_physical_console import sibling


@pytest.mark.parametrize('setting,error_code', [('max_pending_holds_per_user', 'too_many_holds'),
                                                ('max_future_reservations_per_user', 'too_many_reservations')])
def test_pending_limit_serializes_same_user_across_consoles(world, setting, error_code):
    other = another_game(sibling(world, False))
    user = SimpleNamespace(user_id=make_user('limit_racer')['id'])
    with tx() as conn:
        agent = insert(conn, 'console_agents', {'name': 'sim-2', 'host_name': 'sim-2',
                                                'is_simulated': True, 'status': 'online'})
        conn.execute('update consoles set agent_id=%s where id=%s', (agent['id'], other['console']['id']))
        conn.execute('update console_connection_configs set agent_id=%s where console_id=%s',
                     (agent['id'], other['console']['id']))
        conn.execute("insert into global_settings(key,value) values (%s,'1') "
                     "on conflict(key) do update set value=excluded.value", (setting,))
    first_created, release_first, second_started = Event(), Event(), Event()

    def attempt(w, first):
        try:
            with tx() as conn:
                conn.execute('set local statement_timeout=10000')
                if not first:
                    second_started.set()
                scheduling.create_reservation(user, w['game']['id'], 30, 'scheduled', at(2, 8),
                                              None, True, w['console']['id'], conn=conn)
                if first:
                    first_created.set()
                    assert release_first.wait(15)
            return 'created'
        except AppError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(attempt, world, True)
        try:
            assert first_created.wait(8)
            second = pool.submit(attempt, other, False)
            assert second_started.wait(8)
            assert not wait([second], timeout=3).done
        finally:
            release_first.set()
        assert first.result(timeout=10) == 'created'
        assert second.result(timeout=10) == error_code
    with tx() as conn:
        assert one(conn, "select count(*) n from reservations where user_id=%s and status='pending_payment'",
                   (user.user_id,))['n'] == 1


def test_creation_user_lock_allows_foreign_key_checks(world):
    user = SimpleNamespace(user_id=make_user('key_share')['id'])
    with tx() as conn:
        scheduling.create_reservation(user, world['game']['id'], 30, 'scheduled', at(2, 8),
                                      None, True, world['console']['id'], conn=conn)

        def check_key_share():
            with tx() as other:
                other.execute('set local lock_timeout=2000')
                return one(other, 'select id from users where id=%s for key share', (user.user_id,))

        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(check_key_share).result(timeout=5)['id'] == user.user_id


def test_chargeback_waits_for_user_before_locking_reservation(world):
    user = make_user('chargeback_order')
    api = login(user)
    response = reserve(api, world, 30, 'scheduled', at(2, 8))
    assert response.status_code == 201, response.text
    reservation_id = response.json()['id']
    assert pay(api, reservation_id).status_code == 200
    with tx() as conn:
        payment_id = one(conn, 'select id from payments where reservation_id=%s', (reservation_id,))['id']

    started = Event()
    worker_pid = []

    def chargeback():
        with tx() as conn:
            conn.execute('set local statement_timeout=10000')
            worker_pid.append(one(conn, 'select pg_backend_pid() pid')['pid'])
            started.set()
            return payments.apply_status(conn, payment_id, 'charged_back', 'webhook')

    with ThreadPoolExecutor(max_workers=1) as pool:
        with tx() as conn:
            conn.execute('select id from users where id=%s for no key update', (user['id'],))
            future = pool.submit(chargeback)
            assert started.wait(5)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                if one(conn, 'select cardinality(pg_blocking_pids(%s)) n', (worker_pid[0],))['n']:
                    break
                sleep(0.05)
            else:
                raise AssertionError('chargeback não aguardou a trava do usuário')
            conn.execute('select id from reservations where id=%s for update nowait', (reservation_id,))
        assert future.result(timeout=10) == 'charged_back'


@pytest.mark.parametrize('state,blocked', [('valid', True), ('expired', False), ('cancelled', False)])
def test_future_limit_counts_only_valid_pending(world, state, blocked):
    other = another_game(sibling(world, False))
    user = SimpleNamespace(user_id=make_user('future_limit')['id'])
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('max_future_reservations_per_user','1') "
                     "on conflict(key) do update set value=excluded.value")
        first = scheduling.create_reservation(user, world['game']['id'], 30, 'scheduled', at(2, 8),
                                              None, True, world['console']['id'], conn=conn)
        if state == 'expired':
            conn.execute("update reservations set hold_expires_at=%s where id=%s",
                         (scheduling.timeutil.now() - timedelta(seconds=1), first['id']))
        elif state == 'cancelled':
            scheduling.release_reservation(conn, first, 'cancelled', 'teste', user.user_id)
    if blocked:
        with pytest.raises(AppError) as error, tx() as conn:
            scheduling.create_reservation(user, other['game']['id'], 30, 'scheduled', at(2, 8),
                                          None, True, other['console']['id'], conn=conn)
        assert error.value.code == 'too_many_reservations'
    else:
        with tx() as conn:
            scheduling.create_reservation(user, other['game']['id'], 30, 'scheduled', at(2, 8),
                                          None, True, other['console']['id'], conn=conn)
