"""Card 476: jogo errado sem correção, encerra a sessão com um único estorno e avisa cliente e equipe."""
from app.core.db import one, tx
from app.services import recovery, sessions
from conftest import admin_api, at
from test_console_reconnect import active, row


def status(sid, n, **extra):
    data = {'session_id': str(sid), 'session_active': True, 'streaming': True, 'seconds_without_video': 0, **extra}
    sessions.apply_console_status(sid, data, n)


def count(sql, *params):
    with tx() as conn:
        return one(conn, sql, params)['n']


def refunds(rid):
    with tx() as conn:
        return conn.execute('''select f.amount_cents, p.amount_cents paid from refunds f
            join payments p on p.id=f.payment_id where p.reservation_id=%s''', (rid,)).fetchall()


def test_wrong_game_ends_session_with_one_full_refund_and_notices(world, freeze):
    admin_api()
    _, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 20))
    for _ in range(3):   # o agente repete o estado até a sessão acabar
        status(sid, n, ps5_screen_recovery='wrong_game', ps5_wrong_game=str(sid))
    s = row(sid)
    assert s['status'] == 'ended' and s['end_reason'] == 'failure'
    [refund] = refunds(rid)
    assert refund['amount_cents'] == refund['paid'] > 0
    assert count("select count(*) n from notifications where event_code='wrong_game_ended'") == 1
    assert count("select count(*) n from notifications where event_code='staff_incident'") >= 1
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        assert recovery.eligibility(conn, r) is None   # sem remarcação ou estorno em dobro


def test_wrong_game_reaches_the_api_even_with_the_player_disconnected(world, freeze):
    _, rid, sid = active(world, freeze)
    sessions.apply_console_status(sid, {'session_id': None, 'session_active': False, 'streaming': False,
                                        'ps5_wrong_game': str(sid)},
                                  freeze(at(2, 8, 20)))
    assert row(sid)['end_reason'] == 'failure' and len(refunds(rid)) == 1


def test_wrong_game_of_another_session_is_ignored(world, freeze):
    _, rid, sid = active(world, freeze)
    status(sid, freeze(at(2, 8, 20)), ps5_wrong_game='00000000-0000-0000-0000-000000000000')
    assert row(sid)['status'] == 'active' and refunds(rid) == []


def test_unverified_title_keeps_session_and_warns_staff_once(world, freeze):
    admin_api()
    _, rid, sid = active(world, freeze)
    for second in (0, 5):
        status(sid, freeze(at(2, 8, 20).replace(second=second)), ps5_title_unverified=True)
    assert row(sid)['status'] == 'active' and refunds(rid) == []
    assert count("select count(*) n from session_events where session_id=%s and event_type='console_title_unverified'",
                 sid) == 1
    assert count("select count(*) n from notifications where event_code='staff_incident'") == 1
