"""Card 470: o tempo do jogador fica parado enquanto a tela do PS5 é conferida."""
from datetime import timedelta

import pytest

from app.core.db import one, tx
from app.services import console_reconnect, sessions
from conftest import at, login, make_user, pay, reserve
from test_console_reconnect import active, confirm_video, row

END = at(2, 8, 30)


def status(sid, n, streaming=True, screen=None, **extra):
    data = {'session_active': True, 'streaming': streaming, 'seconds_without_video': 0 if streaming else 10,
            **({'ps5_screen_recovery': screen} if screen else {}), **extra}
    sessions.apply_console_status(sid, data, n)


def drop_and_return(world, freeze, screen='checking'):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 20))
    status(sid, n, streaming=False)  # queda às 8:19:50
    n = freeze(n + timedelta(seconds=10))
    status(sid, n, screen=screen)
    confirm_video(api, sid)
    return api, rid, sid, n


@pytest.mark.parametrize('final', ['confirmed', 'released', 'failed', None])
def test_clock_stays_stopped_until_check_ends_and_credit_covers_it(world, freeze, final):
    api, _, sid, n = drop_and_return(world, freeze)
    n = freeze(n + timedelta(seconds=30))
    status(sid, n, screen='reopening')
    assert row(sid)['console_down_since'] and row(sid)['contract_ends_at'] == END
    state = api.get(f'/sessions/{sid}').json()
    assert state['remaining_seconds'] == 610
    assert state['console_connection']['state'] == 'player_connecting'
    n = freeze(n + timedelta(seconds=10))
    status(sid, n, screen=final)
    s = row(sid)
    assert s['console_down_since'] is None
    assert s['contract_ends_at'] == END + timedelta(seconds=60)


def test_check_finished_before_video_still_waits_for_browser(world, freeze):
    api, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 20))
    status(sid, n, streaming=False)
    status(sid, freeze(n + timedelta(seconds=5)), screen='checking')
    status(sid, freeze(n + timedelta(seconds=10)), screen='confirmed')
    assert row(sid)['console_down_since']
    freeze(n + timedelta(seconds=20))
    confirm_video(api, sid)
    assert row(sid)['contract_ends_at'] == END + timedelta(seconds=30)


def test_stuck_check_is_released_at_the_current_deadline(world, freeze):
    _, _, sid, _ = drop_and_return(world, freeze)
    deadline = row(sid)['console_reconnect_deadline']
    console_reconnect.resolve_console_outages(freeze(deadline - timedelta(seconds=1)))
    assert row(sid)['console_down_since']
    console_reconnect.resolve_console_outages(freeze(deadline + timedelta(seconds=2)))
    s = row(sid)
    assert s['status'] == 'active' and s['console_down_since'] is None
    assert s['contract_ends_at'] > END


def test_pending_check_without_browser_video_still_fails_at_deadline(world, freeze):
    _, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 20))
    status(sid, n, streaming=False)
    status(sid, freeze(n + timedelta(seconds=10)), screen='checking')
    console_reconnect.resolve_console_outages(freeze(n + timedelta(seconds=200)))
    assert row(sid)['end_reason'] == 'failure'


def test_next_booking_releases_with_capped_credit_instead_of_failing(world, freeze):
    api, rid, sid = active(world, freeze)
    other = login(make_user('next470'))
    with tx() as conn:
        conn.execute("update reservations set blocked_until=ends_at+interval '1 minute', setup_minutes=1 where id=%s", (rid,))
    booked = reserve(other, world, 10, mode='scheduled', start_at=at(2, 8, 32))
    assert booked.status_code == 201, booked.text
    assert pay(other, booked.json()['id']).status_code == 200
    n = freeze(at(2, 8, 29))
    status(sid, n, streaming=False)
    status(sid, freeze(n + timedelta(seconds=2)), screen='checking')
    confirm_video(api, sid)
    assert row(sid)['console_down_since']  # limite: 8:31 (próxima às 8:32 menos a folga)
    console_reconnect.resolve_console_outages(freeze(at(2, 8, 31) + timedelta(seconds=1)))
    s = row(sid)
    assert s['status'] == 'active' and s['console_down_since'] is None
    assert s['contract_ends_at'] == END + timedelta(seconds=60)  # só o que cabe até a próxima


def test_short_drop_seen_only_in_history_also_stops_the_clock(world, freeze):
    api, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 20))
    outages = [{'sequence': 7, 'started_seconds_ago': 8, 'ended_seconds_ago': 1}]
    status(sid, n, screen='checking', outages=outages)
    assert row(sid)['console_down_since'] == n - timedelta(seconds=8)
    confirm_video(api, sid)
    n = freeze(n + timedelta(seconds=30))
    status(sid, n, screen='confirmed', outages=outages)
    assert row(sid)['console_down_since'] is None
    assert row(sid)['contract_ends_at'] == END + timedelta(seconds=38)


def test_profile_guard_path_forwards_the_screen_check(world, freeze, monkeypatch):
    from app.services import profile_guard
    _, _, sid = active(world, freeze)
    seen = []
    monkeypatch.setattr(console_reconnect, '_apply_status', lambda _sid, data, *a, **k: seen.append(data))
    n = freeze(at(2, 8, 20))
    with tx() as conn:
        s = one(conn, 'select * from game_sessions where id=%s', (sid,))
        profile_guard.apply_status(conn, {**s, 'profile_guard_enabled': True, 'profile_generation': 1,
            'profile_generation_floor': 1, 'profile_version': 1, 'profile_proof_at': n,
            'profile_interrupted_at': n},
            {'session_id': str(sid), 'screen_state': 'inconclusiva', 'streaming': False,
             'ps5_screen_recovery': 'checking'}, n)
    assert seen[0]['ps5_screen_recovery'] == 'checking'


def test_new_drop_during_check_gets_its_own_deadline(world, freeze):
    api, _, sid, n = drop_and_return(world, freeze)  # queda 8:19:50, vídeo de volta e confirmado 8:20:10
    again = n + timedelta(seconds=40)
    status(sid, freeze(again), streaming=False)  # nova queda: começou 10 s antes da observação
    s = row(sid)
    assert s['console_down_since'] == again - timedelta(seconds=10)  # relógio continua parado
    assert s['console_reconnect_deadline'] == again + timedelta(seconds=110)
    assert s['contract_ends_at'] == END + timedelta(seconds=50)  # primeira queda creditada até a nova
    back = again + timedelta(seconds=75)  # depois do prazo da primeira queda
    status(sid, freeze(back), screen='checking')
    confirm_video(api, sid)
    status(sid, freeze(back + timedelta(seconds=5)), screen='confirmed')
    s = row(sid)
    assert s['status'] == 'active' and s['console_down_since'] is None
    assert s['contract_ends_at'] == END + timedelta(seconds=140)  # 8:19:50 até 8:22:10, sem buraco
    assert s['uncredited_seconds'] == 0


def test_new_drop_without_new_video_still_ends_at_its_deadline(world, freeze):
    _, _, sid, n = drop_and_return(world, freeze)
    status(sid, freeze(n + timedelta(seconds=40)), streaming=False)
    status(sid, freeze(n + timedelta(seconds=45)), screen='checking')
    console_reconnect.resolve_console_outages(freeze(n + timedelta(seconds=300)))
    assert row(sid)['end_reason'] == 'failure'
