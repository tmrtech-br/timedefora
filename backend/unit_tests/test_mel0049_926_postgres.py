"""Origem persistida da queda e isolamento do worker em cluster descartável."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.core import db
from app.services import console_error_guard, console_reconnect
from test_payment_lock_order_postgres import postgres


def test_guest_recovery_requires_outage_origin_and_no_later_console_error(postgres, monkeypatch):
    monitor, transaction = postgres
    session_id, reservation_id = uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    since = now - timedelta(seconds=20)
    monitor.execute('alter table reservations add column player_count int default 1')
    monitor.execute('create table session_events(id bigint generated always as identity, session_id uuid, event_type text, details jsonb)')
    monitor.execute('insert into reservations(id,player_count) values (%s,2)', (reservation_id,))
    with transaction() as conn:
        s = {'id': session_id, 'reservation_id': reservation_id, 'user_id': uuid4(), 'status': 'active',
             'profile_guard_enabled': False, 'console_observed_at': None, 'console_down_since': since}
        monkeypatch.setattr(console_reconnect, 'tx', lambda: nullcontext(conn))
        monkeypatch.setattr(console_reconnect, 'lock_session', lambda *args, **kw: s)
        monkeypatch.setattr(console_reconnect, 'get_settings', lambda *args: {'console_error_guard_enabled': True})
        monkeypatch.setattr(console_error_guard, 'report_inconclusive', lambda *args: None)
        accepted = []
        monkeypatch.setattr(console_reconnect, '_apply_status', lambda sid, data, *args, **kw: accepted.append(data))
        data = {'session_id': str(session_id), 'session_active': True, 'streaming': True,
                'guest_seat_state': 'active', 'seconds_without_video': 0,
                'console_error': {'result': 'inconclusivo', 'seconds': 0}}
        console_reconnect.apply_console_status(session_id, data, now)
        assert accepted == []
        conn.execute('insert into session_events(session_id,event_type,details) values (%s,%s,%s)',
                     (session_id, 'console_disconnected', Jsonb({'since': since.isoformat(), 'source': 'guest'})))
        console_reconnect.apply_console_status(session_id, data, now)
        assert len(accepted) == 1 and accepted[-1]['streaming'] is True
        conn.execute('insert into session_events(session_id,event_type,details) values (%s,%s,%s)',
                     (session_id, 'console_guard_error_during_outage', Jsonb({'since': since.isoformat()})))
        console_reconnect.apply_console_status(session_id, data, now)
        assert len(accepted) == 1


def test_worker_savepoint_rolls_back_writes_and_callbacks(postgres):
    monitor, transaction = postgres
    monitor.execute('create table worker_test(id integer)')
    with transaction() as conn:
        actions = []
        token = db._commit_actions.set((conn, actions))
        try:
            try:
                with db.isolated_savepoint(conn):
                    conn.execute('insert into worker_test values (1)')
                    db.after_commit(conn, lambda: None)
                    raise RuntimeError('falha simulada')
            except RuntimeError:
                pass
            with db.isolated_savepoint(conn):
                conn.execute('insert into worker_test values (2)')
            assert conn.execute('select id from worker_test').fetchall() == [{'id': 2}]
            assert actions == []
        finally:
            db._commit_actions.reset(token)
