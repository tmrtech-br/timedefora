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


def _make_sibling(w):
    """Outro cadastro do mesmo aparelho físico (associado enquanto o aparelho está ocioso)."""
    with tx() as conn:
        mine = one(conn, 'select * from consoles where id=%s', (w['console']['id'],))
        sibling = insert(conn, 'consoles', {'code': 'PS5-IRMAO', 'name': 'Irmão', 'platform_id': mine['platform_id'],
                                            'status': 'online', 'agent_id': mine['agent_id']})
        conn.execute('update consoles set physical_device_id=%s where id=%s', (mine['physical_device_id'], sibling['id']))
    return sibling


def _sibling_in_use(w, session, sibling):
    """O irmão está em jogo: a conexão do aparelho não pode ser encerrada."""
    r = reservation(w, timeutil.now() + timedelta(minutes=45))
    with tx() as conn:
        insert(conn, 'game_sessions', dict(reservation_id=r['id'], user_id=r['user_id'], console_id=sibling['id'],
            status='active', adapter_method='remote_play_native', contract_starts_at=r['starts_at'],
            contract_ends_at=r['ends_at']))


def _continue_session(w, session, sibling):
    successor = reservation(w, timeutil.now() + timedelta(minutes=5))
    with tx() as conn:
        following = insert(conn, 'game_sessions', dict(reservation_id=successor['id'],
            user_id=successor['user_id'], console_id=successor['console_id'], status='active',
            adapter_method='remote_play_native', contract_starts_at=successor['starts_at'],
            contract_ends_at=successor['ends_at']))
        insert(conn, 'session_events', dict(session_id=session['id'], event_type='continued',
                                            details=Jsonb({'session_id': str(following['id'])})))


@pytest.mark.parametrize('answer', [AdapterResult(False, False, message='recusado'), None])
@pytest.mark.parametrize('in_use', [_continue_session, _sibling_in_use])
def test_refused_revoke_without_exception_stays_pending_on_console_in_use(diagnostic_transport, monkeypatch, in_use, answer):
    w, adapter, _ = diagnostic_transport
    sibling = _make_sibling(w)
    session, _ = ended_session(w, adapter)
    in_use(w, session, sibling)
    stops = []
    monkeypatch.setattr(type(adapter), 'revoke_input',
                        lambda *a, **k: answer)
    monkeypatch.setattr(type(adapter), 'stop_stream', lambda *a, **k: stops.append(1))

    sessions.dispatch_agent_cleanup(session['id'])

    assert not stops
    assert pending_cleanup(session['id'])
    with tx() as conn:
        rows = conn.execute("select action, details from audit_logs where record_id=%s and action like 'agent.stop.%%'",
                            (str(session['id']),)).fetchall()
    actions = {row['action']: row['details'] for row in rows}
    assert 'agent.stop.finished' not in actions
    assert actions['agent.stop.failed']['reason'] == 'agent_revoke_refused'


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


def failed_reasons(session_id):
    with tx() as conn:
        rows = conn.execute("select details from audit_logs where record_id=%s and action='agent.stop.failed'",
                            (str(session_id),)).fetchall()
    return sorted(row['details'].get('reason', '') for row in rows)


def retry_cleanup(session_id):
    with tx() as conn:
        conn.execute('update game_sessions set agent_cleanup_attempt_until=null where id=%s', (session_id,))
    sessions.dispatch_agent_cleanup(session_id)


def test_new_refusal_reason_is_recorded_after_an_earlier_failure(diagnostic_transport, monkeypatch):
    w, adapter, _ = diagnostic_transport
    session, _ = ended_session(w, adapter)

    def offline(*args, **kwargs):
        raise AdapterError('agent_unreachable', 'offline')

    monkeypatch.setattr(type(adapter), 'revoke_input', lambda *a, **k: AdapterResult(True, False))
    monkeypatch.setattr(type(adapter), 'stop_stream', offline)
    sessions.dispatch_agent_cleanup(session['id'])
    _continue_session(w, session, None)
    monkeypatch.setattr(type(adapter), 'revoke_input', lambda *a, **k: AdapterResult(False, False))

    retry_cleanup(session['id'])
    retry_cleanup(session['id'])

    assert failed_reasons(session['id']) == ['agent_revoke_refused', 'agent_unreachable']


def test_stuck_cleanup_alerts_staff_once_without_any_preparation(diagnostic_transport, monkeypatch):
    w, adapter, _ = diagnostic_transport
    session, _ = ended_session(w, adapter, ended_seconds_ago=120)
    _continue_session(w, session, None)
    make_user('operador419', roles=('operator',))
    monkeypatch.setattr(type(adapter), 'revoke_input', lambda *a, **k: AdapterResult(False, False))

    sessions.dispatch_agent_cleanup()
    first = staff_alerts()
    sessions.dispatch_agent_cleanup()

    assert pending_cleanup(session['id'])
    assert first and len(staff_alerts()) == len(first)


def test_worker_cycle_does_not_alert_a_cleanup_that_just_started(diagnostic_transport, monkeypatch):
    w, adapter, _ = diagnostic_transport
    session, _ = ended_session(w, adapter, ended_seconds_ago=5)
    _continue_session(w, session, None)
    make_user('operador419', roles=('operator',))
    monkeypatch.setattr(type(adapter), 'revoke_input', lambda *a, **k: AdapterResult(False, False))

    sessions.dispatch_agent_cleanup()

    assert pending_cleanup(session['id'])
    assert not staff_alerts()

