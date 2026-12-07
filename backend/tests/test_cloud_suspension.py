from datetime import timedelta

import psycopg
import pytest

from app.core import timeutil
from app.core.db import insert, one, tx
from app.core.errors import AppError
from app.services import cloud_suspension, preparation, sessions
from conftest import TEST_DB, admin_api, at, login, make_user, pay, reserve


@pytest.fixture
def paused(world, monkeypatch):
    player = login(make_user('cloud_player'))
    reservation = reserve(player, world, 10, mode='scheduled', start_at=at(2, 8))
    assert reservation.status_code == 201, reservation.text
    rid = reservation.json()['id']
    assert pay(player, rid).status_code == 200
    until = timeutil.now() + timedelta(minutes=10)
    with tx() as conn:
        insert(conn, 'console_preparations', dict(reservation_id=rid, console_id=world['console']['id'],
               last_message=preparation.CLOUD_PAUSED, attempt_until=until))
    state = dict(active=True, blocked_until=until.timestamp(), operation_id='op')
    def command(ref, action, payload=None):
        if action == 'status':
            return state.copy()
        # O lock permanece durante o recibo; outra sessão/preparo não pode avançar.
        with psycopg.connect(TEST_DB) as other:
            with pytest.raises(psycopg.errors.LockNotAvailable):
                other.execute('select id from consoles where id=%s for update nowait', (ref.console_id,))
        state['active'] = False
        return {'released': True, 'request_id': payload['request_id']}
    monkeypatch.setattr(cloud_suspension, '_command', command)
    return rid, state


def test_release_clears_paused_preparation_after_receipt(world, paused):
    rid, _ = paused
    api, actor = admin_api('cloud_super')
    cid = world['console']['id']
    path = f'/admin/consoles/{cid}/cloud-suspension'
    assert api.get(path).json()['active'] is True
    response = api.post(path+'/release', json={'reason': 'Conferi o console fisicamente'})
    assert response.status_code == 200, response.text
    with tx() as conn:
        row = one(conn, 'select * from console_preparations where reservation_id=%s', (rid,))
        assert row['attempt_until'] is None and row['last_message'] == ''
        audit = one(conn, "select * from audit_logs where action='console.cloud_suspension_released' and record_id=%s", (str(cid),))
        assert audit['actor_user_id'] == actor['id']
        assert audit['reason'] == 'Conferi o console fisicamente'
        assert audit['details']['result'] == 'ok'
    assert api.post(path+'/release', json={'reason': 'Segunda tentativa de liberação'}).status_code == 409


@pytest.mark.parametrize('code', ['agent_unavailable', 'not_implemented', 'journal_invalid'])
def test_failure_preserves_pause_and_audits(world, paused, monkeypatch, code):
    rid, _ = paused
    def fail(*a, **kw):
        raise AppError(502, code, 'Agente não confirmou')
    monkeypatch.setattr(cloud_suspension, '_command', fail)
    api, actor = admin_api('cloud_failure')
    cid = world['console']['id']
    response = api.post(f'/admin/consoles/{cid}/cloud-suspension/release', json={'reason': 'Conferi o console antes da tentativa'})
    assert response.status_code == 502
    with tx() as conn:
        row = one(conn, 'select * from console_preparations where reservation_id=%s', (rid,))
        assert row['attempt_until'] is not None and row['last_message'] == preparation.CLOUD_PAUSED
        audit = one(conn, "select * from audit_logs where action='console.cloud_suspension_released' and record_id=%s", (str(cid),))
        assert audit['actor_user_id'] == actor['id'] and audit['details']['error_code'] == code


@pytest.mark.parametrize('status', ['ready', 'active'])
def test_session_blocks_before_agent(world, monkeypatch, status):
    player = login(make_user('cloud_session'))
    reservation = reserve(player, world, 10, mode='scheduled', start_at=at(2, 8))
    assert pay(player, reservation.json()['id']).status_code == 200
    with tx() as conn:
        row = one(conn, 'select * from reservations where id=%s', (reservation.json()['id'],))
        session = sessions.prepare_session(conn, row)
        conn.execute('update game_sessions set status=%s where id=%s', (status, session['id']))
    monkeypatch.setattr(cloud_suspension, '_command', lambda *a, **kw: pytest.fail('agente chamado com sessão'))
    api, _ = admin_api('cloud_busy')
    response = api.post(f"/admin/consoles/{world['console']['id']}/cloud-suspension/release", json={'reason': 'Conferi o console antes da tentativa'})
    assert response.status_code == 409, response.text
