"""BUG-0036: o retorno do agente não significa imagem no navegador."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier

import pytest

from app.core.db import tx, one
from app.gamebridge.contract import StreamMetrics
from app.services import console_reconnect, recovery, sessions
from conftest import admin_api, at, login, make_user, pay, reserve
from test_console_reconnect import active, observe, row


def ready(api, sid, generation=None, token=True):
    if generation is None:
        generation = row(sid)['console_video_generation']
    headers = {}
    if token:
        headers['X-Input-Token'] = api.input_token
    return api.post(f'/sessions/{sid}/video-ready', json={'video_generation': generation}, headers=headers)


def test_streaming_waits_for_browser_then_credits_once(world, freeze):
    api, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n, seconds=10)
    observe(sid, freeze(n + timedelta(seconds=20)), streaming=True)
    s = row(sid)
    assert s['console_down_since'] == n - timedelta(seconds=10)
    assert s['contract_ends_at'] == at(2, 8, 30)
    assert api.get(f'/sessions/{sid}').json()['console_connection']['state'] == 'player_connecting'
    assert api.post(f'/sessions/{sid}/input', json={'command': {'name': 'cross'}},
                    headers={'X-Input-Token': api.input_token}).status_code == 403
    assert api.get(f'/sessions/{sid}/webrtc-config',
                   headers={'X-Input-Token': api.input_token}).status_code == 200
    generation = s['console_video_generation']
    observe(sid, freeze(n + timedelta(seconds=25)), streaming=True)
    assert row(sid)['console_video_generation'] == generation
    freeze(n + timedelta(seconds=35))
    assert ready(api, sid).status_code == 200
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=45)
    assert ready(api, sid).status_code == 200
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=45)
    assert row(sid)['console_video_generation'] == generation


def test_ack_requires_token_and_current_agent_video(world, freeze):
    api, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n)
    assert ready(api, sid, token=False).status_code == 403
    assert ready(api, sid).status_code == 200
    assert row(sid)['console_down_since'] is not None
    observe(sid, freeze(n + timedelta(seconds=20)), streaming=True)
    assert ready(api, sid, generation=0).status_code == 200
    assert row(sid)['console_down_since'] is not None


@pytest.mark.parametrize('late', [20, 37])
def test_unconfirmed_video_after_drop_ends_without_deducting_time(world, freeze, late):
    api, rid, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n)
    observe(sid, freeze(n + timedelta(seconds=20)), streaming=True)
    sessions.resolve_console_outages(freeze(n + timedelta(seconds=20 + late)))
    assert row(sid)['status'] == 'active'  # relógio parado, sem encerrar aos 20 s
    sessions.resolve_console_outages(freeze(n + timedelta(seconds=300 + late)))
    s = row(sid)
    assert s['status'] == 'ended'
    assert s['end_reason'] == 'failure'
    assert s['console_down_since'] is None
    assert s['contract_ends_at'] == at(2, 8, 30)
    assert s['seconds_used'] == 290
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        assert recovery.eligibility(conn, r)['minutes'] == 26


def test_browser_grace_can_cross_agent_deadline(world, freeze):
    api, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n)
    deadline = row(sid)['console_reconnect_deadline']
    observe(sid, freeze(deadline), streaming=True)
    sessions.resolve_console_outages(freeze(deadline + timedelta(seconds=19)))
    assert row(sid)['status'] == 'active'
    assert row(sid)['console_down_since'] is not None
    sessions.resolve_console_outages(freeze(deadline + timedelta(seconds=20)))
    s = row(sid)
    assert s['status'] == 'ended'
    assert s['end_reason'] == 'failure'
    assert s['console_down_since'] is None
    assert s['contract_ends_at'] == at(2, 8, 30)
    assert s['seconds_used'] == 290


@pytest.mark.parametrize('finish', ['worker', 'ack'])
def test_next_booking_ends_browser_grace_without_extension(world, freeze, finish):
    api, _, sid = active(world, freeze)
    nxt = reserve(api, world, 10, mode='scheduled', start_at=at(2, 8, 30))
    assert nxt.status_code == 201
    assert pay(api, nxt.json()['id']).status_code == 200
    n = freeze(at(2, 8, 29) + timedelta(seconds=40))
    observe(sid, n)
    observe(sid, freeze(n + timedelta(seconds=10)), streaming=True)
    freeze(at(2, 8, 30))
    if finish == 'ack':
        assert ready(api, sid).status_code == 200
    else:
        sessions.resolve_console_outages(at(2, 8, 30))
    assert row(sid)['end_reason'] == 'failure'
    assert row(sid)['contract_ends_at'] == at(2, 8, 30)


def test_video_ready_is_rate_limited_and_ignores_client_time(world, freeze):
    api, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n)
    observe(sid, freeze(n + timedelta(seconds=10)), streaming=True)
    freeze(n + timedelta(seconds=12))
    response = api.post(f'/sessions/{sid}/video-ready',
        json={'video_generation': row(sid)['console_video_generation'], 'at': at(2, 9).isoformat()},
        headers={'X-Input-Token': api.input_token})
    assert response.status_code in (200, 422)
    if response.status_code == 422:
        assert ready(api, sid).status_code == 200
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=22)
    responses = [ready(api, sid).status_code for _ in range(21)]
    assert 429 in responses
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=22)


def test_concurrent_ack_and_fallback_only_credit_once(world, freeze):
    api, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n)
    observe(sid, freeze(n + timedelta(seconds=10)), streaming=True)
    n = freeze(n + timedelta(seconds=30))
    generation = row(sid)['console_video_generation']
    barrier = Barrier(2)
    def ack():
        barrier.wait(5)
        sessions.video_ready(sid, api.input_token, generation)
    def fallback():
        barrier.wait(5)
        sessions.resolve_console_outages(n)
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(ack), pool.submit(fallback)
        a.result(8)
        b.result(8)
    s = row(sid)
    assert (
        (s['status'] == 'active' and s['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=40))
        or (s['end_reason'] == 'failure' and s['contract_ends_at'] == at(2, 8, 30))
    )
    with tx() as conn:
        expected = 1 if s['status'] == 'active' else 0
        assert one(conn, "select count(*) n from session_events where session_id=%s and event_type='console_reconnected'", (sid,))['n'] == expected


def test_previous_generation_and_revoked_token_cannot_credit_new_outage(world, freeze):
    api, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n)
    observe(sid, freeze(n + timedelta(seconds=10)), streaming=True)
    generation = row(sid)['console_video_generation']
    assert ready(api, sid).status_code == 200
    end = row(sid)['contract_ends_at']
    observe(sid, freeze(n + timedelta(seconds=40)), seconds=10)
    observe(sid, freeze(n + timedelta(seconds=50)), streaming=True)
    assert ready(api, sid, generation=generation).status_code == 200
    assert row(sid)['contract_ends_at'] == end
    with tx() as conn:
        conn.execute("update session_input_tokens set revoked_at=%s where session_id=%s", (n, sid))
    assert ready(api, sid).status_code == 403
    assert row(sid)['contract_ends_at'] == end


def test_ack_without_open_outage_and_invalid_generation_never_extend(world, freeze):
    api, _, sid = active(world, freeze)
    end = row(sid)['contract_ends_at']
    assert ready(api, sid).status_code == 200
    for generation in [True, -1, '0', 2**63]:
        assert ready(api, sid, generation=generation).status_code == 422
    assert row(sid)['contract_ends_at'] == end


def test_migration_079_is_idempotent(world):
    sql = (Path(__file__).parents[1] / 'migrations/079_player_video_ready.sql').read_text(encoding='utf-8')
    with tx() as conn:
        conn.execute(sql)
        conn.execute(sql)


def test_expired_token_only_receives_media_during_bounded_grace(world, freeze):
    api, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 29) + timedelta(seconds=50))
    observe(sid, n)
    observe(sid, freeze(at(2, 8, 30) + timedelta(seconds=10)), streaming=True)
    headers = {'X-Input-Token': api.input_token}
    assert api.get(f'/sessions/{sid}/webrtc-config', headers=headers).status_code == 200
    freeze(at(2, 8, 34) + timedelta(seconds=51))
    assert api.get(f'/sessions/{sid}/webrtc-config', headers=headers).status_code == 403
    assert ready(api, sid).status_code == 403
    sessions.resolve_console_outages(at(2, 8, 34) + timedelta(seconds=51))
    assert row(sid)['end_reason'] == 'failure'
    assert row(sid)['contract_ends_at'] == at(2, 8, 30)
    assert api.get(f'/sessions/{sid}/webrtc-config', headers=headers).status_code == 403


def _real_console(world, monkeypatch):
    class RealStub:
        simulated = False
        def start_stream(self, ref, session_id):
            return type('Stream', (), {'ok': True, 'simulated': False, 'to_dict': lambda self: {'mode': 'webrtc'}})()
        def get_metrics(self, ref, session_id):
            return StreamMetrics()
        def revoke_input(self, ref, session_id):
            pass
        def stop_stream(self, ref, session_id, **kw):
            return type('Res', (), {'ok': True})()

    for service in (sessions, console_reconnect):
        original = service.get_adapter
        monkeypatch.setattr(service, 'get_adapter',
                            lambda method, original=original: RealStub() if method == 'remote_play_native' else original(method))


def _as_real_session(rid):
    # A reserva é feita com o console simulado; só a sessão passa a ser de console real.
    with tx() as conn:
        conn.execute("""update console_connection_configs set method='remote_play_native'
                        where console_id=(select console_id from reservations where id=%s)""", (rid,))
        conn.execute("update game_sessions set adapter_method='remote_play_native' where reservation_id=%s", (rid,))


@pytest.fixture
def initial_media_wait(world, freeze, monkeypatch, request):
    _real_console(world, monkeypatch)
    started = freeze(at(2, 8))
    if hasattr(request, 'param'):
        admin, _ = admin_api()
        response = admin.put('/admin/settings/console_reconnect_timeout_seconds', json={'value': request.param})
        assert response.status_code == 200, response.text
    api = login(make_user('voluntary_end'))
    rid = reserve(api, world, 30).json()['id']
    assert pay(api, rid).status_code == 200
    _as_real_session(rid)
    joined = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text
    sid = joined.json()['session_id']
    assert row(sid)['console_down_since'] == started
    assert row(sid)['console_agent_video_at'] == started
    return api, rid, sid


def assert_voluntary_end_credit(api, rid, sid, ended_at, seconds, minutes):
    response = api.post(f'/sessions/{sid}/end')
    assert response.status_code == 200, response.text
    s = row(sid)
    assert s['status'] == 'ended' and s['end_reason'] == 'user_ended'
    assert s['seconds_used'] == 0 and s['uncredited_seconds'] == seconds
    assert s['console_down_since'] is None
    with tx() as conn:
        outage = one(conn, 'select ended_at from session_console_outages where session_id=%s', (sid,))
        assert outage['ended_at'] == ended_at
        assert one(conn, 'select count(*) n from refunds where reservation_id=%s', (rid,))['n'] == 0
        payment = one(conn, 'select amount_cents, status from payments where reservation_id=%s', (rid,))
        assert payment['status'] == 'approved'
    state = api.get(f'/sessions/{sid}').json()
    assert state['console_connection']['recovery_available'] is bool(minutes)
    options = api.get(f'/reservations/{rid}/recovery')
    if minutes:
        assert options.status_code == 200, options.text
        assert options.json()['minutes'] == minutes
        assert options.json()['refund_cents'] == (payment['amount_cents'] * minutes + 29) // 30
    else:
        assert options.status_code == 409 and options.json()['code'] == 'not_recoverable'
        refund = api.post(f'/reservations/{rid}/platform-refund')
        assert refund.status_code == 409 and refund.json()['code'] == 'not_refundable'


@pytest.mark.parametrize(('offset', 'expected_seconds', 'expected_minutes'), [(-1, 0, 0), (0, 120, 2), (1, 121, 3)])
def test_voluntary_end_at_initial_video_deadline(initial_media_wait, freeze, offset, expected_seconds, expected_minutes):
    api, rid, sid = initial_media_wait
    deadline = row(sid)['console_reconnect_deadline']
    ended_at = freeze(deadline + timedelta(seconds=offset))
    assert_voluntary_end_credit(api, rid, sid, ended_at, expected_seconds, expected_minutes)


@pytest.mark.parametrize('initial_media_wait', [15], indirect=True)
@pytest.mark.parametrize(('elapsed', 'expected_seconds'), [(14, 0), (15, 0), (16, 0), (19, 0), (20, 20), (21, 21)])
def test_voluntary_end_at_initial_browser_grace(initial_media_wait, freeze, elapsed, expected_seconds):
    api, rid, sid = initial_media_wait
    s = row(sid)
    started = s['console_down_since']
    assert s['console_reconnect_deadline'] == started + timedelta(seconds=15)
    ended_at = freeze(started + timedelta(seconds=elapsed))
    assert_voluntary_end_credit(api, rid, sid, ended_at, expected_seconds, int(expected_seconds > 0))


@pytest.mark.parametrize('elapsed', [19, 20, 21])
def test_voluntary_end_preserves_confirmed_media_outage_at_browser_grace(initial_media_wait, freeze, elapsed):
    api, rid, sid = initial_media_wait
    deadline = row(sid)['console_reconnect_deadline']
    observe(sid, freeze(deadline - timedelta(seconds=10)))
    assert row(sid)['console_agent_video_at'] is None
    observe(sid, freeze(deadline), streaming=True)
    assert row(sid)['console_agent_video_at'] == deadline
    ended_at = freeze(deadline + timedelta(seconds=elapsed))
    assert_voluntary_end_credit(api, rid, sid, ended_at, 120 + elapsed, 3)


def test_voluntary_end_preserves_active_media_failure_before_deadline(initial_media_wait, freeze):
    api, rid, sid = initial_media_wait
    start = row(sid)['console_down_since']
    observe(sid, freeze(start + timedelta(seconds=10)))
    assert row(sid)['console_agent_video_at'] is None
    ended_at = freeze(start + timedelta(seconds=11))
    assert_voluntary_end_credit(api, rid, sid, ended_at, 11, 1)


def test_initial_connection_waits_for_video_ready_and_credits_wait(world, freeze, monkeypatch):
    _real_console(world, monkeypatch)
    freeze(at(2, 8))
    api = login(make_user('init_ok'))
    rid = reserve(api, world, 30).json()['id']
    assert pay(api, rid).status_code == 200
    _as_real_session(rid)
    joined = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text
    sid = joined.json()['session_id']
    api.input_token = joined.json()['input_token']
    s = row(sid)
    assert s['console_down_since'] == at(2, 8)
    assert s['console_agent_video_at'] == at(2, 8)
    assert s['console_video_generation'] == 1
    assert api.get(f'/sessions/{sid}').json()['console_connection']['state'] == 'player_connecting'
    assert api.post(f'/sessions/{sid}/input', json={'command': {'name': 'cross'}},
                    headers={'X-Input-Token': api.input_token}).status_code == 403
    assert api.get(f'/sessions/{sid}/webrtc-config',
                   headers={'X-Input-Token': api.input_token}).status_code == 200
    freeze(at(2, 8) + timedelta(seconds=5))
    assert ready(api, sid).status_code == 200
    s = row(sid)
    assert s['console_down_since'] is None
    assert s['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=5)
    assert api.get(f'/sessions/{sid}').json()['console_connection']['state'] == 'connected'


def test_initial_connection_never_confirming_video_ends_without_deducting_time(world, freeze, monkeypatch):
    _real_console(world, monkeypatch)
    freeze(at(2, 8))
    api = login(make_user('init_fail'))
    rid = reserve(api, world, 30).json()['id']
    assert pay(api, rid).status_code == 200
    _as_real_session(rid)
    joined = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text
    sid = joined.json()['session_id']
    sessions.resolve_console_outages(freeze(at(2, 8) + timedelta(seconds=119)))
    assert row(sid)['status'] == 'active'
    assert row(sid)['console_down_since'] == at(2, 8)
    sessions.resolve_console_outages(freeze(at(2, 8) + timedelta(seconds=120)))
    s = row(sid)
    assert s['status'] == 'ended'
    assert s['end_reason'] == 'failure'
    assert s['seconds_used'] == 0
    assert s['uncredited_seconds'] == 120
    assert s['contract_ends_at'] == at(2, 8, 30)
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        assert recovery.eligibility(conn, r)['minutes'] == 30


def test_initial_connection_never_invades_next_booking(world, freeze, monkeypatch):
    _real_console(world, monkeypatch)
    freeze(at(2, 8))
    api = login(make_user('init_next'))
    rid = reserve(api, world, 30).json()['id']
    assert pay(api, rid).status_code == 200
    nxt = reserve(api, world, 10, mode='scheduled', start_at=at(2, 8, 30))
    assert nxt.status_code == 201, nxt.text
    assert pay(api, nxt.json()['id']).status_code == 200
    freeze(at(2, 8, 29) + timedelta(seconds=50))
    _as_real_session(rid)
    joined = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text
    sid = joined.json()['session_id']
    sessions.resolve_console_outages(freeze(at(2, 8, 30)))
    s = row(sid)
    assert s['status'] == 'ended'
    assert s['end_reason'] == 'failure'
    assert s['seconds_used'] == 0
    assert s['contract_ends_at'] == at(2, 8, 30)
