from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from app.services import recovery, sessions


@pytest.mark.parametrize(('reason', 'outage', 'elapsed', 'minutes'), [
    ('user_ended', 'initial', 10, None),
    ('user_ended', 'initial_without_connection', 10, None),
    ('user_ended', 'initial', 120, 2),
    ('user_ended', 'after_video', 10, 1),
    ('user_ended', 'agent_down', 10, 1),
    ('failure', 'initial', 120, 30),
])
def test_ending_during_media_wait_preserves_only_eligible_recovery(monkeypatch, reason, outage, elapsed, minutes):
    start = datetime(2026, 12, 2, 11, tzinfo=timezone.utc)
    session = {
        'id': 'session', 'status': 'active',
        'first_connected_at': None if outage == 'initial_without_connection' else start,
        'reservation_id': 'reservation', 'console_id': 'console', 'user_id': 'player',
        'console_down_since': start,
        'console_agent_video_at': None if outage == 'agent_down' else start,
        'console_reconnect_deadline': start + timedelta(minutes=2),
        'contract_ends_at': start + timedelta(minutes=30),
        'uncredited_seconds': 0,
    }
    reservation = {'id': 'reservation', 'status': 'completed', 'minutes': 30}
    conn = Mock()

    def execute(query, params):
        result = Mock()
        if query.startswith('select 1 from session_console_outages'):
            result.fetchone.return_value = {'exists': 1} if outage == 'after_video' else None
        elif query.startswith('select * from session_capacity_video_outages'):
            result.fetchall.return_value = []  # card 449: sem episódio de lotação
        elif query.startswith('select 1 from session_capacity_video_outages'):
            result.fetchone.return_value = None
        elif query.startswith('update session_console_outages'):
            pass
        elif query.startswith('update game_sessions set console_down_since'):
            session.update(console_down_since=None, console_reconnect_deadline=None, console_agent_video_at=None)
            session['uncredited_seconds'] += params[0]
            result.fetchone.return_value = session
        elif query.startswith('update game_sessions set status'):
            session.update(status=params[0], end_reason=params[2], seconds_used=params[3])
            result.rowcount = 1
        elif query.startswith(('update session_input_tokens', 'update session_connections', 'update reservations')):
            pass
        elif query.startswith('select r.code, g.title'):
            result.fetchone.return_value = {'code': 'RES', 'title': 'Jogo'}
        elif query.startswith('select * from reservations'):
            result.fetchone.return_value = reservation
        elif query.startswith('select * from game_sessions'):
            result.fetchone.return_value = session if reason == 'failure' or session['uncredited_seconds'] else None
        elif query.startswith('select * from payments'):
            result.fetchone.return_value = {'id': 'payment', 'amount_cents': 3000}
        elif query.startswith('select coalesce(sum(amount_cents)'):
            result.fetchone.return_value = {'s': 0}
        else:
            pytest.fail(f'Consulta inesperada: {query}')
        return result

    conn.execute.side_effect = execute
    monkeypatch.setattr(sessions.timeutil, 'now', lambda: start + timedelta(seconds=elapsed))
    monkeypatch.setattr(sessions, 'lock_session', lambda *_: session)
    monkeypatch.setattr(sessions, 'used_seconds', lambda *_: 0)
    monkeypatch.setattr(sessions, '_event', Mock())
    incident = Mock()
    monkeypatch.setattr(sessions, 'incident', incident)
    monkeypatch.setattr(sessions.owner_settlements, 'refresh', Mock())
    monkeypatch.setattr(sessions.scheduling, 'recompute_queue', Mock())
    monkeypatch.setattr(sessions.scheduling, 'compact_queue', Mock())
    monkeypatch.setattr(sessions.notifications, 'notify', Mock())

    sessions.end_session(conn, session, reason)

    eligibility = recovery.eligibility(conn, reservation)
    assert eligibility == (None if minutes is None else {
        'minutes': minutes, 'refund_cents': minutes * 100, 'payment_id': 'payment',
    })
    assert incident.called == (minutes is not None)
    assert session['status'] == 'ended' and session['console_down_since'] is None
