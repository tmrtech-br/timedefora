from datetime import timedelta

import pytest

from app.core import timeutil
from app.core.db import insert, one, tx
from app.services import preparation
from conftest import at, login, make_user, pay, reserve


@pytest.fixture
def queued(world, freeze):
    user = login(make_user('queue_failure'))
    first = reserve(user, world, 10, 'scheduled', at(2, 8)).json()['id']
    assert pay(user, first).status_code == 200
    second = reserve(user, world, 10, 'scheduled', at(2, 8, 10)).json()['id']
    assert pay(user, second).status_code == 200
    freeze(at(2, 8, 10))
    return first, second


@pytest.mark.parametrize('cloud', [False, True])
def test_failure_releases_attempt_but_preserves_cloud_pause(world, queued, cloud):
    first, second = queued
    until = timeutil.now() + timedelta(minutes=5)
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (first,))
        p = insert(conn, 'console_preparations', dict(reservation_id=first, console_id=r['console_id'],
            attempt_until=until, last_message=preparation.CLOUD_PAUSED if cloud else 'running'))
        preparation._fail(conn, r, p, 'Preparation deadline exceeded')
        failed = one(conn, 'select * from console_preparations where id=%s', (p['id'],))
        assert failed['status'] == 'failed'
        assert failed['attempt_until'] == (until if cloud else None)
        if cloud:
            assert preparation.cloud_pause_until(failed, timeutil.now()) == until
        claim = preparation._claim(conn, second, timeutil.now())
        if cloud:
            assert claim == 'pending'
            successor = one(conn, 'select * from console_preparations where reservation_id=%s', (second,))
            assert preparation.cloud_pause_until(successor, timeutil.now()) == until
        else:
            assert isinstance(claim, tuple)


def test_legacy_failed_attempt_does_not_block_claim(world, queued):
    first, second = queued
    with tx() as conn:
        conn.execute("update reservations set status='needs_resolution' where id=%s", (first,))
        insert(conn, 'console_preparations', dict(reservation_id=first, console_id=world['console']['id'],
            status='failed', attempt_until=timeutil.now()+timedelta(minutes=5)))
        assert isinstance(preparation._claim(conn, second, timeutil.now()), tuple)


def test_pending_cloud_pause_is_transferred_atomically(world, queued):
    first, second = queued
    until = timeutil.now() + timedelta(minutes=5)
    with tx() as conn:
        old = insert(conn, 'console_preparations', dict(reservation_id=first, console_id=world['console']['id'],
            status='pending', attempt_until=until, last_message=preparation.CLOUD_PAUSED))
        assert preparation._claim(conn, second, timeutil.now()) == 'pending'
        successor = one(conn, 'select * from console_preparations where reservation_id=%s', (second,))
        assert preparation.cloud_pause_until(successor, timeutil.now()) == until
        assert one(conn, 'select attempt_until from console_preparations where id=%s', (old['id'],))['attempt_until'] is None
