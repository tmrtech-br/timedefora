"""Card 419: limpeza presa de uma sessão encerrada não pode travar o console em silêncio."""
from datetime import timedelta

import pytest
from psycopg.types.json import Jsonb

from app.core import timeutil
from app.core.db import insert, one, tx
from app.gamebridge import AdapterError
from app.gamebridge.contract import AdapterResult
from app.services import preparation, sessions
from conftest import make_user
from test_diagnostic_lease_cleanup import diagnostic_transport, selected_world  # noqa: F401
from test_preparation_lease_cleanup import open_preparation, reservation


def ended_session(w, adapter, *, ended_seconds_ago=0):
    """Sessão encerrada com limpeza pendente, ainda dona da concessão do console."""
    r = reservation(w)
    p, _, lease = open_preparation(w, r, adapter)
    ended = timeutil.now() - timedelta(seconds=ended_seconds_ago)
    with tx() as conn:
        conn.execute("update console_preparations set status='ready', attempt_until=null where id=%s", (p['id'],))
        session = insert(conn, 'game_sessions', dict(reservation_id=r['id'], user_id=r['user_id'],
            console_id=r['console_id'], status='ended', adapter_method='remote_play_native',
            contract_starts_at=r['starts_at'], contract_ends_at=r['ends_at'], ended_at=ended,
            agent_cleanup_pending=True))
        conn.execute("update reservations set status='completed' where id=%s", (r['id'],))
    return session, lease


def pending_cleanup(session_id):
    with tx() as conn:
        return one(conn, 'select agent_cleanup_pending from game_sessions where id=%s',
                   (session_id,))['agent_cleanup_pending']


def test_expired_lease_does_not_stop_the_session_cleanup(diagnostic_transport):
    w, adapter, _ = diagnostic_transport
    session, lease = ended_session(w, adapter)
    with tx() as conn:
        conn.execute("update operational_leases set expires_at=clock_timestamp()-interval '1 minute'")

    sessions.dispatch_agent_cleanup(session['id'])

    assert not pending_cleanup(session['id'])
    with tx() as conn:
        assert one(conn, 'select released_at from operational_leases where generation=%s',
                   (lease['generation'],))['released_at']


def _refuse_revoke(*args, **kwargs):
    raise AdapterError('operation_cleanup_pending', 'Aguarde a limpeza confirmada.')


@pytest.mark.parametrize('stop', ['refused', 'error', 'continued'])
def test_failed_revoke_stays_pending_unless_stop_is_confirmed(diagnostic_transport, monkeypatch, stop):
    w, adapter, _ = diagnostic_transport
    session, _ = ended_session(w, adapter)
    calls = []

    def stop_stream(*args, **kwargs):
        calls.append(1)
        if stop == 'error':
            raise AdapterError('agent_unreachable', 'offline')
        return AdapterResult(False, False, message='recusado')

    if stop == 'continued':
        successor = reservation(w, timeutil.now() + timedelta(minutes=5))
        with tx() as conn:
            following = insert(conn, 'game_sessions', dict(reservation_id=successor['id'],
                user_id=successor['user_id'], console_id=successor['console_id'], status='active',
                adapter_method='remote_play_native', contract_starts_at=successor['starts_at'],
                contract_ends_at=successor['ends_at']))
            insert(conn, 'session_events', dict(session_id=session['id'], event_type='continued',
                                                details=Jsonb({'session_id': str(following['id'])})))
    monkeypatch.setattr(type(adapter), 'revoke_input', _refuse_revoke)
    monkeypatch.setattr(type(adapter), 'stop_stream', stop_stream)

    sessions.dispatch_agent_cleanup(session['id'])

    assert pending_cleanup(session['id'])
    # Console em uso pela sessão contínua: nunca encerrar a conexão dela.
    assert len(calls) == (0 if stop == 'continued' else 1)


def staff_alerts():
    with tx() as conn:
        return conn.execute("select id from notifications where dedupe_key like %s", ('cleanup_blocked:%',)).fetchall()


def test_preparation_blocked_by_cleanup_records_reason_and_alerts_staff_once(diagnostic_transport):
    w, adapter, _ = diagnostic_transport
    ended_session(w, adapter, ended_seconds_ago=120)
    make_user('operador419', roles=('operator',))
    r = reservation(w)

    assert preparation.ensure_now(r['id']) == 'pending'
    first = staff_alerts()
    assert preparation.ensure_now(r['id']) == 'pending'

    with tx() as conn:
        p = one(conn, 'select * from console_preparations where reservation_id=%s', (r['id'],))
    assert p['last_message'].startswith(preparation.CLEANUP_BLOCKED)
    assert p['attempts'] == 0
    assert first and len(staff_alerts()) == len(first)
    message = preparation._timeout_message(p)
    assert 'indisponíveis' not in message and preparation.CLEANUP_BLOCKED in message


def test_cleanup_that_just_started_does_not_alert(diagnostic_transport):
    w, adapter, _ = diagnostic_transport
    ended_session(w, adapter, ended_seconds_ago=5)
    make_user('operador419', roles=('operator',))
    r = reservation(w)

    assert preparation.ensure_now(r['id']) == 'pending'

    assert not staff_alerts()
