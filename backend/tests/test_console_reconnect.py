"""Autoridade e contabilidade de queda console-agente (banco exclusivo de testes)."""
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from app import worker
from app.core.db import one, tx
from app.core import timeutil
from app.gamebridge import AdapterError
from app.services import sessions, recovery
from conftest import at, login, make_user, pay, reserve, admin_api


def active(world, freeze):
    freeze(at(2, 8))
    api = login(make_user('reconnect'))
    rid = reserve(api, world, 30).json()['id']
    assert pay(api, rid).status_code == 200
    joined = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text
    sid = joined.json()['session_id']
    api.input_token = joined.json()['input_token']
    with tx() as conn:
        conn.execute("update game_sessions set adapter_method='remote_play_native' where id=%s", (sid,))
    return api, rid, sid


def observe(sid, n, streaming=False, seconds=10):
    sessions.apply_console_status(sid, {'session_active': True, 'streaming': streaming,
        'seconds_without_video': seconds, 'video_generation': 2 if streaming else 1}, n)


def row(sid):
    with tx() as conn:
        return one(conn, 'select * from game_sessions where id=%s', (sid,))


def confirm_video(api, sid):
    response = api.post(f'/sessions/{sid}/video-ready',
        json={'video_generation': row(sid)['console_video_generation']},
        headers={'X-Input-Token': api.input_token})
    assert response.status_code == 200, response.text


def test_drop_starts_at_last_frame_and_recovery_extends_all_deadlines(world, freeze):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n, seconds=10)
    s = row(sid)
    assert s['console_down_since'] == n - timedelta(seconds=10)
    assert s['console_reconnect_deadline'] == n + timedelta(seconds=110)
    n = freeze(n + timedelta(seconds=20))
    observe(sid, n, streaming=True)
    observe(sid, n, streaming=True)  # repetição não concede duas vezes
    confirm_video(api, sid)
    s = row(sid)
    assert s['console_down_since'] is None
    assert s['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=30)
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        token = one(conn, 'select * from session_input_tokens where session_id=%s and revoked_at is null', (sid,))
        assert r['ends_at'] == s['contract_ends_at'] == token['expires_at']
        assert r['blocked_until'] == s['contract_ends_at']
        assert one(conn, "select count(*) n from session_events where session_id=%s and event_type='console_reconnected'", (sid,))['n'] == 1
    state = api.get(f'/sessions/{sid}').json()
    assert state['console_connection']['state'] == 'connected'


@pytest.mark.parametrize('same_player', [False, True])
def test_partial_extension_respects_next_booking_and_setup(world, freeze, same_player):
    api, rid, sid = active(world, freeze)
    other = api if same_player else login(make_user('next_player'))
    with tx() as conn:
        conn.execute("update reservations set blocked_until=ends_at+interval '1 minute', setup_minutes=1 where id=%s", (rid,))
    response = reserve(other, world, 10, mode='scheduled', start_at=at(2, 8, 32))
    assert response.status_code == 201, response.text
    assert pay(other, response.json()['id']).status_code == 200
    n = freeze(at(2, 8, 5))
    observe(sid, n, seconds=10)
    n = freeze(n + timedelta(seconds=80))
    observe(sid, n, streaming=True)
    freeze(n + timedelta(seconds=15))  # O navegador também consumiu parte da folga da agenda.
    confirm_video(api, sid)
    s = row(sid)
    assert s['uncredited_seconds'] == 45
    assert s['contract_ends_at'] == at(2, 8, 31)
    freeze(at(2, 8, 31))
    # O término agora exige uma observação do agente no fim contratual.
    observe(sid, timeutil.now(), streaming=True, seconds=0)
    with tx() as conn:
        worker._end_expired_sessions(conn, timeutil.now())
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        assert recovery.eligibility(conn, r)['minutes'] == 1
        assert one(conn, 'select count(*) n from service_incidents where reservation_id=%s', (rid,))['n'] == 1
    assert row(sid)['end_reason'] == 'time_up'


def test_deadline_expired_counts_only_played_time_even_agent_unreachable(world, freeze):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n, seconds=10)
    n = freeze(n + timedelta(seconds=111))
    sessions.resolve_console_outages(n)
    assert row(sid)['status'] == 'active'
    sessions.resolve_console_outages(freeze(n + timedelta(seconds=6)))
    s = row(sid)
    assert s['end_reason'] == 'failure' and s['seconds_used'] == 290
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        assert recovery.eligibility(conn, r)['minutes'] == 26


def test_contract_expiring_during_open_outage_waits_for_recovery(world, freeze):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 29) + timedelta(seconds=50))
    observe(sid, n, seconds=10)
    n = freeze(at(2, 8, 30) + timedelta(seconds=10))
    with tx() as conn:
        worker._end_expired_sessions(conn, n)
    assert row(sid)['status'] == 'active'
    observe(sid, n, streaming=True)
    confirm_video(api, sid)
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=30)


def test_two_outages_and_user_end_exclude_all_lost_time(world, freeze):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n, seconds=10)
    observe(sid, freeze(n + timedelta(seconds=20)), streaming=True)
    confirm_video(api, sid)
    observe(sid, freeze(at(2, 8, 10)), seconds=10)
    freeze(at(2, 8, 10) + timedelta(seconds=20))
    assert api.post(f'/sessions/{sid}/end').status_code == 200
    s = row(sid)
    assert s['end_reason'] == 'user_ended' and s['seconds_used'] == 560
    assert s['uncredited_seconds'] == 30
    observe(sid, freeze(at(2, 8, 11)), streaming=True)
    assert row(sid)['uncredited_seconds'] == 30
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        assert recovery.eligibility(conn, r)['minutes'] == 1


def test_unreachable_or_inactive_agent_does_not_start_outage(world, freeze):
    api, rid, sid = active(world, freeze)
    sessions.apply_console_status(sid, None, timeutil.now())
    sessions.apply_console_status(sid, {'session_active': False, 'streaming': False, 'seconds_without_video': 60}, timeutil.now())
    assert row(sid)['console_down_since'] is None


def test_reconnect_timeout_parameter_range_and_default(world):
    adm, _ = admin_api()
    assert adm.get('/admin/settings').json()['values']['console_reconnect_timeout_seconds'] == 120
    for value in [0, 14, 301, True, '120']:
        assert adm.put('/admin/settings/console_reconnect_timeout_seconds', json={'value': value}).status_code == 422
    for value in [15, 120, 300]:
        assert adm.put('/admin/settings/console_reconnect_timeout_seconds', json={'value': value}).status_code == 200


@pytest.mark.parametrize('actor', ['user', 'admin'])
def test_reconnect_racing_with_end_is_idempotent(world, freeze, actor):
    from types import SimpleNamespace
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n, seconds=10)
    n = freeze(n + timedelta(seconds=20))
    barrier = Barrier(2)
    def reconnect():
        barrier.wait(5)
        observe(sid, n, streaming=True)
    def finish():
        barrier.wait(5)
        if actor == 'user':
            sessions.user_end(SimpleNamespace(user_id=str(row(sid)['user_id'])), sid)
        else:
            with tx() as conn:
                sessions.admin_terminate(conn, sid, 'Encerramento concorrente em teste', None)
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(reconnect), pool.submit(finish)
        a.result(8); b.result(8)
    s = row(sid)
    assert s['seconds_used'] == 290
    assert s['status'] == 'ended'
    assert s['uncredited_seconds'] in (0, 30)
    with tx() as conn:
        assert one(conn, "select count(*) n from session_events where session_id=%s and event_type='ended'", (sid,))['n'] == 1
        assert one(conn, 'select count(*) n from session_input_tokens where session_id=%s and revoked_at is null', (sid,))['n'] == 0
    observe(sid, freeze(n + timedelta(seconds=1)), streaming=True)
    assert row(sid)['contract_ends_at'] == s['contract_ends_at']


def test_join_racing_reconnect_keeps_token_deadline_consistent(world, freeze):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n, seconds=10)
    n = freeze(n + timedelta(seconds=20))
    barrier = Barrier(2)
    def reconnect():
        barrier.wait(5)
        observe(sid, n, streaming=True)
    def join():
        barrier.wait(5)
        return api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(reconnect), pool.submit(join)
        a.result(8)
        response = b.result(8)
    assert response.status_code == 200, response.text
    with tx() as conn:
        token = one(conn, 'select expires_at from session_input_tokens where session_id=%s and revoked_at is null', (sid,))
    assert token['expires_at'] == row(sid)['contract_ends_at']


def test_slow_agent_holds_no_transaction_and_does_not_block_expiration(world, freeze, monkeypatch):
    import time
    from threading import Event
    from app.services import console_reconnect as reconnect
    api, rid, sid = active(world, freeze)
    entered, release = Event(), Event()
    class SlowAdapter:
        simulated = False
        def get_stream_status(self, ref, session_id):
            entered.set()
            assert release.wait(5)
            raise AdapterError('agent_unreachable', 'Sem resposta em teste')
    original = reconnect.get_adapter
    monkeypatch.setattr(reconnect, 'get_adapter', lambda method: SlowAdapter() if method == 'remote_play_native' else original(method))
    try:
        reconnect.poll_console_sessions(timeutil.now())
        assert entered.wait(1)
        with tx() as conn:
            assert reconnect.lock_session(conn, sid, skip_locked=True)
        n = freeze(at(2, 8, 31))
        started = time.monotonic()
        worker.tick()
        assert time.monotonic() - started < 3
        assert row(sid)['end_reason'] == 'time_up'
        assert row(sid)['console_down_since'] is None
    finally:
        release.set()
        with reconnect._pending_lock:
            futures = list(reconnect._pending.values())
            reconnect._pending.clear()
        for future in futures:
            future.result(3)


def test_next_occupant_releases_console_during_open_outage(world, freeze):
    api, rid, sid = active(world, freeze)
    next_r = reserve(api, world, 10, mode='scheduled', start_at=at(2, 8, 30))
    assert next_r.status_code == 201, next_r.text
    assert pay(api, next_r.json()['id']).status_code == 200
    n = freeze(at(2, 8, 29))
    observe(sid, n, seconds=0)
    sessions.resolve_console_outages(freeze(at(2, 8, 30)))
    assert row(sid)['status'] == 'active'
    sessions.resolve_console_outages(freeze(at(2, 8, 30) + timedelta(seconds=7)))
    assert row(sid)['end_reason'] == 'failure'
    assert row(sid)['seconds_used'] == 29 * 60


def test_two_outages_recovered_between_api_polls_are_credited_once(world, freeze):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 10))
    snapshot = {'session_active': True, 'session_id': sid, 'streaming': True, 'seconds_without_video': 0,
        'outages': [{'sequence': 1, 'started_seconds_ago': 300, 'ended_seconds_ago': 270},
                    {'sequence': 2, 'started_seconds_ago': 100, 'ended_seconds_ago': 80}]}
    sessions.apply_console_status(sid, snapshot, n)
    sessions.apply_console_status(sid, snapshot, n + timedelta(seconds=1))
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=50)
    with tx() as conn:
        assert one(conn, 'select count(*) n from session_console_outages where session_id=%s', (sid,))['n'] == 2


def test_locked_snapshot_is_retried_without_losing_closed_outage(world, freeze):
    from threading import Event
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 10))
    snapshot = {'session_active': True, 'session_id': sid, 'streaming': True, 'seconds_without_video': 0,
        'outages': [{'sequence': 1, 'started_seconds_ago': 300, 'ended_seconds_ago': 270}]}
    entered, release = Event(), Event()
    def hold():
        with tx() as conn:
            conn.execute('select id from reservations where id=%s for update', (rid,))
            entered.set()
            assert release.wait(4)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(hold)
        try:
            assert entered.wait(1)
            sessions.apply_console_status(sid, snapshot, n)
        finally:
            release.set()
            future.result(4)
    sessions.apply_console_status(sid, snapshot, n + timedelta(seconds=1))
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=30)


def test_delayed_status_waits_for_browser_without_reopening_credited_history(world, freeze):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    sessions.apply_console_status(sid, {'session_active': True, 'streaming': False, 'seconds_without_video': 10,
        'outages': [{'sequence': 1, 'started_seconds_ago': 10, 'ended_seconds_ago': None}]}, n)
    # O status anterior chegou atrasado; o histórico informa quando a imagem realmente voltou.
    sessions.apply_console_status(sid, {'session_active': True, 'streaming': True, 'seconds_without_video': 0,
        'outages': [{'sequence': 1, 'started_seconds_ago': 20, 'ended_seconds_ago': 15}]}, freeze(n + timedelta(seconds=10)))
    assert row(sid)['console_down_since'] is not None
    confirm_video(api, sid)
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=20)
    sessions.apply_console_status(sid, {'session_active': True, 'streaming': True, 'seconds_without_video': 0,
        'outages': [{'sequence': 1, 'started_seconds_ago': 20, 'ended_seconds_ago': 15}]},
        freeze(n + timedelta(seconds=11)))
    assert row(sid)['console_down_since'] is None
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=20)
