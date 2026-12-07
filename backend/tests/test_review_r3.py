"""O bônus de entrada não pode consumir direitos de quedas anteriores."""
from datetime import timedelta

from app.core.db import one, tx
from app.services import recovery, sessions
from conftest import at, pay, reserve
from test_console_reconnect import active, confirm_video, observe, row
from test_recuperacao import _falhou_durante_sessao


def test_join_bonus_cannot_erase_uncredited_time_on_later_failure(world, freeze):
    with tx() as conn:
        conn.execute("update global_settings set value='300' where key='join_bonus_seconds'")
        conn.execute("insert into global_settings(key,value) values ('console_reconnect_timeout_seconds','300')")
    api, rid, sid = active(world, freeze)
    following = reserve(api, world, 10, mode='scheduled', start_at=at(2, 8, 35))
    assert following.status_code == 201, following.text
    assert pay(api, following.json()['id']).status_code == 200
    observe(sid, freeze(at(2, 8, 10)), seconds=0)
    observe(sid, freeze(at(2, 8, 15) - timedelta(milliseconds=500)), streaming=True, seconds=0)
    confirm_video(api, sid)
    assert row(sid)['uncredited_seconds'] == 300
    observe(sid, freeze(at(2, 8, 35) - timedelta(seconds=1)), seconds=0)
    sessions.resolve_console_outages(freeze(at(2, 8, 35)))
    assert row(sid)['status'] == 'active'
    sessions.resolve_console_outages(freeze(at(2, 8, 35) + timedelta(seconds=7)))
    s = row(sid)
    assert s['end_reason'] == 'failure' and s['seconds_used'] == 1799
    assert s['uncredited_seconds'] == 301
    options = api.get(f'/reservations/{rid}/recovery')
    assert options.status_code == 200, options.text
    assert options.json()['minutes'] == 6
    assert options.json()['refund_cents'] == 1000


def test_failure_recovery_is_capped_at_reservation_minutes(world, freeze):
    _, rid, _ = _falhou_durante_sessao(world, freeze)
    with tx() as conn:
        conn.execute('update game_sessions set uncredited_seconds=100000 where reservation_id=%s', (rid,))
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        assert recovery.eligibility(conn, r)['minutes'] == r['minutes'] == 60
