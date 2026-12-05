"""BUG-0036: o retorno do agente não significa imagem no navegador."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier

import pytest

from app.core.db import tx, one
from app.services import sessions
from conftest import at, reserve, pay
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
def test_old_browser_falls_back_at_twenty_seconds(world, freeze, late):
    api, _, sid = active(world, freeze)
    n = freeze(at(2, 8, 5))
    observe(sid, n)
    observe(sid, freeze(n + timedelta(seconds=20)), streaming=True)
    sessions.resolve_console_outages(freeze(n + timedelta(seconds=20 + late)))
    assert row(sid)['console_down_since'] is None
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=50)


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
    assert row(sid)['console_down_since'] is None
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=140)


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
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=40)
    with tx() as conn:
        assert one(conn, "select count(*) n from session_events where session_id=%s and event_type='console_reconnected'", (sid,))['n'] == 1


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
    freeze(at(2, 8, 30) + timedelta(seconds=31))
    assert api.get(f'/sessions/{sid}/webrtc-config', headers=headers).status_code == 403
    assert ready(api, sid).status_code == 403
    sessions.resolve_console_outages(at(2, 8, 30) + timedelta(seconds=31))
    assert row(sid)['contract_ends_at'] == at(2, 8, 30) + timedelta(seconds=50)
    assert api.get(f'/sessions/{sid}/webrtc-config', headers=headers).status_code == 200
