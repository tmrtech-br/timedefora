"""R1: renovação autorizada em PostgreSQL descartável, relógio simulado."""
from datetime import timedelta
from types import SimpleNamespace
import time

import pytest

from app.core import security, timeutil
from app.core.db import insert, tx
from app.core.errors import AppError
from app.services import operational_leases as leases
from conftest import Api, at, make_user
from test_ps5_selection import selected_world
from test_operational_leases import claim


def reservation(w, user, n, *, status='active'):
    with tx() as conn:
        return insert(conn, 'reservations', dict(code='RENEW-TEST', user_id=user['id'], game_id=w['game']['id'],
            console_id=w['console']['id'], assignment_id=w['assignment']['id'], mode='scheduled', minutes=60,
            starts_at=n, ends_at=n+timedelta(hours=1), blocked_until=n+timedelta(hours=1),
            hold_expires_at=n+timedelta(minutes=5), price_cents=100, total_cents=100, status=status))


def test_real_authority_keeps_one_hour_session_alive_and_caps_contract(selected_world, freeze, monkeypatch, tmp_path):
    from consoleagent import operational_lease as local
    w = selected_world
    n = freeze(at(2, 8))
    user = make_user('renewplayer')
    booking = reservation(w, user, n)
    with tx() as conn:
        session = insert(conn, 'game_sessions', dict(reservation_id=booking['id'], user_id=user['id'],
            console_id=w['console']['id'], status='active', adapter_method='simulated',
            contract_starts_at=n, contract_ends_at=n+timedelta(hours=1)))
    grant = claim(w)
    monkeypatch.setattr(local, 'time', SimpleNamespace(time=lambda: timeutil.now().timestamp(),
                                                     monotonic=lambda: timeutil.now().timestamp()))
    guard = local.LeaseGuard(tmp_path)
    guard.accept(grant)
    operation = {'session_id': str(session['id'])}
    for offset in range(10, 3600, 10):
        freeze(n+timedelta(seconds=offset))
        renewed = leases.renew_for_agent(w['agent']['id'], grant, operation)
        assert guard.renew(renewed) and guard.live(grant['console_id'])
        assert renewed['expires_at'] <= (n+timedelta(hours=1)).timestamp()
    freeze(n+timedelta(hours=1))
    with pytest.raises(AppError):
        leases.renew_for_agent(w['agent']['id'], grant, operation)
    assert not guard.live(grant['console_id'])
    guard.finish(grant, confirmed=True)


@pytest.mark.parametrize('kind', ['preparation', 'diagnostic', 'recognition'])
def test_operation_renewal_stops_when_cancelled_or_revoked(selected_world, freeze, kind):
    w = selected_world
    n = freeze(at(2, 8))
    grant = claim(w)
    operation = {'job_running': True}
    with tx() as conn:
        conn.execute('update consoles set owner_approved_at=%s where id=%s', (n, w['console']['id']))
        conn.execute('update operational_leases set requested_by=%s where generation=%s',
                     (w['owner']['id'], grant['generation']))
    if kind == 'preparation':
        booking = reservation(w, make_user('prepplayer'), n, status='confirmed')
        operation['reservation_id'] = str(booking['id'])
        with tx() as conn:
            insert(conn, 'console_preparations', dict(reservation_id=booking['id'], console_id=w['console']['id'],
                status='pending', attempt_until=n+timedelta(minutes=3)))
    elif kind == 'diagnostic':
        operation = {'job_running': True}
        with tx() as conn:
            insert(conn, 'console_diagnostic_runs', dict(console_id=w['console']['id'], requested_by=w['owner']['id'],
                status='running', started_at=n))
    for offset in (10, 30, 50, 70):
        freeze(n+timedelta(seconds=offset))
        assert leases.renew_for_agent(w['agent']['id'], grant, operation)['generation'] == grant['generation']
    with tx() as conn:
        if kind == 'preparation':
            conn.execute("update console_preparations set status='failed'")
        elif kind == 'diagnostic':
            conn.execute("update console_diagnostic_runs set status='cancelled'")
        else:
            conn.execute('update users set deleted_at=%s where id=%s', (timeutil.now(), w['owner']['id']))
    with pytest.raises(AppError):
        leases.renew_for_agent(w['agent']['id'], grant, operation)


def test_agent_authentication_is_bound_to_lease(selected_world, freeze):
    w = selected_world
    n = freeze(at(2, 8))
    grant = claim(w)
    with tx() as conn:
        conn.execute('update console_agents set credential_hash=%s where id=%s',
                     (security.sha256('synthetic-renew'), w['agent']['id']))
        conn.execute('update consoles set owner_approved_at=%s where id=%s', (n, w['console']['id']))
        conn.execute('update operational_leases set requested_by=%s where generation=%s',
                     (w['owner']['id'], grant['generation']))
        insert(conn, 'console_agents', {'name': 'foreign', 'host_name': 'unused',
                                       'credential_hash': security.sha256('synthetic-other')})
    body = {**{k: grant[k] for k in ('generation', 'console_id', 'binding')}, 'operation': {'job_running': True}}
    api = Api()
    url = '/agents/operational-leases/renew'
    assert api.post(url, json=body).status_code == 401
    assert api.post(url, json=body, headers={'Authorization': 'Bearer synthetic-other'}).status_code == 409
    assert api.post(url, json=body, headers={'Authorization': 'Bearer synthetic-renew'}).status_code == 200


def test_diagnostic_cancelled_before_first_renewal_cannot_become_generic_job(selected_world, freeze):
    from app.core.context import actor_id_var
    w = selected_world
    n = freeze(at(2, 8))
    with tx() as conn:
        conn.execute('update consoles set owner_approved_at=%s where id=%s', (n, w['console']['id']))
        diagnostic = insert(conn, 'console_diagnostic_runs', dict(console_id=w['console']['id'],
            requested_by=w['owner']['id'], status='running', started_at=n))
    token = actor_id_var.set(str(w['owner']['id']))
    try:
        grant = claim(w)
    finally:
        actor_id_var.reset(token)
    with tx() as conn:
        conn.execute("update console_diagnostic_runs set status='cancelled' where id=%s", (diagnostic['id'],))
    with pytest.raises(AppError):
        leases.renew_for_agent(w['agent']['id'], grant, {'job_running': True})


def test_operator_recognition_preserves_its_permission_and_stops_after_revocation(selected_world):
    from app.core.permissions import action_key
    w = selected_world
    operator = make_user('renewoperator', roles=('client', 'operator'))
    grant = claim(w)
    permission = action_key('POST', '/admin/consoles/{console_id}/launch-scripts/{game_id}/detect')
    with tx() as conn:
        conn.execute('update operational_leases set requested_by=%s,job_permission=%s where generation=%s',
                     (operator['id'], permission, grant['generation']))
    assert leases.renew_for_agent(w['agent']['id'], grant, {'job_running': True})['generation'] == grant['generation']
    with tx() as conn:
        conn.execute('update role_assignments set revoked_at=clock_timestamp() where user_id=%s', (operator['id'],))
    with pytest.raises(AppError):
        leases.renew_for_agent(w['agent']['id'], grant, {'job_running': True})
