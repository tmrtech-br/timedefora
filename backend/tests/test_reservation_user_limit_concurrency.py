"""A concorrência deve ser verificada em PostgreSQL descartável."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

from app.core.db import one, tx
from app.core.errors import AppError
from app.services import scheduling
from conftest import at, make_user
from test_mel0054 import another_game
from test_physical_console import sibling


def test_pending_limit_serializes_same_user_across_consoles(world):
    other = another_game(sibling(world, False))
    user = SimpleNamespace(user_id=make_user('limit_racer')['id'])
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('max_pending_holds_per_user','1') "
                     "on conflict(key) do update set value=excluded.value")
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
                    assert release_first.wait(8)
            return 'created'
        except AppError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(attempt, world, True)
        try:
            assert first_created.wait(8)
            second = pool.submit(attempt, other, False)
            assert second_started.wait(8)
            assert not second.done()
        finally:
            release_first.set()
        assert first.result(timeout=10) == 'created'
        assert second.result(timeout=10) == 'too_many_holds'
    with tx() as conn:
        assert one(conn, "select count(*) n from reservations where user_id=%s and status='pending_payment'",
                   (user.user_id,))['n'] == 1
