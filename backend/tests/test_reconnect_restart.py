"""Decisão persistente na borda do prazo, inclusive sem memória do worker."""
from datetime import timedelta

import pytest

from app.core.db import tx
from app.services import console_reconnect as reconnect
from test_console_reconnect import active, confirm_video, observe, row
from conftest import at


@pytest.mark.parametrize('claimed', [False, True])
def test_restart_after_deadline_accepts_history_recovered_in_time(world, freeze, monkeypatch, claimed):
    api, _, sid = active(world, freeze)
    start = at(2, 8, 5)
    observe(sid, freeze(start), seconds=0)
    deadline = start + timedelta(seconds=120)
    observe(sid, freeze(deadline - timedelta(seconds=4.3)), seconds=115.7)
    now = freeze(deadline + timedelta(seconds=4.2))
    monkeypatch.setattr(reconnect, '_pending', {})
    monkeypatch.setattr(reconnect, '_probe_meta', {})
    if claimed:  # Processo de vida curta marcou a consulta e morreu.
        with tx() as conn:
            conn.execute('update game_sessions set console_status_checked_at=%s where id=%s',
                         (deadline + timedelta(seconds=3), sid))
    reconnect.resolve_console_outages(now)
    assert row(sid)['status'] == 'active'
    reconnect.apply_console_status(sid, {
        'session_active': True, 'streaming': True, 'seconds_without_video': 0,
        'outages': [{'sequence': 1, 'started_seconds_ago': 124.2, 'ended_seconds_ago': 5.7}],
    }, now)
    confirm_video(api, sid)
    s = row(sid)
    assert s['status'] == 'active' and s['console_down_since'] is None
    with tx() as conn:
        outage = conn.execute('select * from session_console_outages where session_id=%s', (sid,)).fetchone()
    assert outage['ended_at'] == now
    assert outage['credited_seconds'] == 125


def test_no_response_has_fixed_ceiling_despite_repeated_claims(world, freeze):
    _, _, sid = active(world, freeze)
    start = freeze(at(2, 8, 5))
    observe(sid, start, seconds=0)
    deadline = row(sid)['console_reconnect_deadline']
    for seconds in [0, 3, 6]:
        now = freeze(deadline + timedelta(seconds=seconds))
        with tx() as conn:
            conn.execute('update game_sessions set console_status_checked_at=%s where id=%s', (now, sid))
        reconnect.resolve_console_outages(now)
        assert row(sid)['status'] == 'active'
    reconnect.resolve_console_outages(freeze(deadline + timedelta(seconds=7)))
    assert row(sid)['end_reason'] == 'failure'


def test_expired_local_query_keeps_recovery_history(world, freeze, monkeypatch):
    from concurrent.futures import Future
    api, _, sid = active(world, freeze)
    start = freeze(at(2, 8, 5))
    observe(sid, start, seconds=0)
    now = freeze(start + timedelta(seconds=124.2))
    future = Future()
    future.set_result(({'session_active': True, 'streaming': True, 'seconds_without_video': 0,
                       'outages': [{'sequence': 9, 'started_seconds_ago': 124.2, 'ended_seconds_ago': 5.7}]}, now, 20))
    monkeypatch.setattr(reconnect, '_pending', {sid: future})
    monkeypatch.setattr(reconnect, '_probe_meta', {sid: {'expires_at': 10, 'stop_event': None}})
    reconnect._apply_completed()
    assert row(sid)['status'] == 'active' and row(sid)['console_agent_video_at'] is not None
    confirm_video(api, sid)
    assert row(sid)['console_down_since'] is None
    assert row(sid)['status'] == 'active'


def test_failed_post_deadline_query_is_persisted_across_restart(world, freeze, monkeypatch):
    _, _, sid = active(world, freeze)
    observe(sid, freeze(at(2, 8, 5)), seconds=0)
    deadline = row(sid)['console_reconnect_deadline']
    reconnect._record_failed_query(sid, deadline - timedelta(seconds=1))
    reconnect.resolve_console_outages(freeze(deadline))
    assert row(sid)['status'] == 'active'
    reconnect._record_failed_query(sid, deadline + timedelta(seconds=1))
    monkeypatch.setattr(reconnect, '_pending', {})
    reconnect.resolve_console_outages(freeze(deadline + timedelta(seconds=2)))
    assert row(sid)['end_reason'] == 'failure'


def test_recovery_at_exact_deadline_is_in_time(world, freeze):
    api, _, sid = active(world, freeze)
    observe(sid, freeze(at(2, 8, 5)), seconds=0)
    observe(sid, freeze(row(sid)['console_reconnect_deadline']), streaming=True, seconds=0)
    confirm_video(api, sid)
    assert row(sid)['status'] == 'active' and row(sid)['console_down_since'] is None
