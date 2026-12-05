from datetime import timedelta

from app.core import timeutil
from app.core.db import all_, insert, one, tx
from app.gamebridge.contract import AdapterResult
from app.services import preparation
from conftest import admin_api, at, login, make_user, pay, reserve


class _StubAdapter:
    simulated = False


def _setup_prepared_reservation(world, username='cloud_inc_player'):
    player = login(make_user(username))
    reservation = reserve(player, world, 10, mode='scheduled', start_at=at(2, 8))
    assert reservation.status_code == 201, reservation.text
    rid = reservation.json()['id']
    assert pay(player, rid).status_code == 200
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        p = insert(conn, 'console_preparations', {
            'reservation_id': r['id'],
            'console_id': r['console_id'],
            'attempts': 1,
            'created_at': timeutil.now(),
        })
    return r, p


def _cloud_res(until_ts, cloud_rule=None):
    data = {
        'cloud_launch': 'unconfirmed',
        'cloud_blocked_until': until_ts,
    }
    if cloud_rule is not None:
        data['cloud_rule'] = cloud_rule
    return AdapterResult(ok=False, simulated=False, message='Abertura cloud inconclusiva.', data=data)


def test_cloud_incidents_recorded_and_three_identical_refusals_fail_preserving_block(world, monkeypatch):
    warned = []
    monkeypatch.setattr(preparation, 'notify_staff', lambda conn, event, variables, dedupe, link: warned.append(dedupe))
    r, p = _setup_prepared_reservation(world)
    n = timeutil.now()
    until = n + timedelta(minutes=10)
    rule = {'reason': 'palavra_bloqueada', 'rule': 'algo deu errado com este jogo'}

    with tx() as conn:
        assert preparation._finish(conn, r, p, _StubAdapter(), _cloud_res(until.timestamp(), rule), None, n) == 'pending'
        p = one(conn, 'select * from console_preparations where id=%s', (p['id'],))
        conn.execute('update console_preparations set attempts=2 where id=%s', (p['id'],))
        p = one(conn, 'select * from console_preparations where id=%s', (p['id'],))
        assert preparation._finish(conn, r, p, _StubAdapter(), _cloud_res(until.timestamp(), rule), None, n) == 'pending'
        conn.execute('update console_preparations set attempts=3 where id=%s', (p['id'],))
        p = one(conn, 'select * from console_preparations where id=%s', (p['id'],))
        assert preparation._finish(conn, r, p, _StubAdapter(), _cloud_res(until.timestamp(), rule), None, n) == 'failed'

        prep = one(conn, 'select * from console_preparations where id=%s', (p['id'],))
        res_row = one(conn, 'select * from reservations where id=%s', (r['id'],))
        incidents = all_(conn, 'select * from ps5_cloud_incidents where preparation_id=%s order by attempt', (p['id'],))

    assert prep['status'] == 'failed'
    assert prep['attempt_until'] == until
    assert res_row['status'] == 'needs_resolution'
    assert [i['outcome'] for i in incidents] == ['paused', 'paused', 'failed']
    assert [i['attempt'] for i in incidents] == [1, 2, 3]
    assert all(i['reason'] == 'palavra_bloqueada' and i['rule'] == 'algo deu errado com este jogo' for i in incidents)
    assert any(d.startswith('staff_incident:') for d in warned)  # falha final avisa a equipe


def test_different_reason_or_rule_does_not_fail_before_three_identical(world):
    r, p = _setup_prepared_reservation(world, 'cloud_inc_diff')
    n = timeutil.now()
    until = n + timedelta(minutes=10)

    with tx() as conn:
        res1 = _cloud_res(until.timestamp(), {'reason': 'palavra_bloqueada', 'rule': 'licenca'})
        res2 = _cloud_res(until.timestamp(), {'reason': 'palavra_bloqueada', 'rule': 'biblioteca'})
        res3 = _cloud_res(until.timestamp(), {'reason': 'tela_home', 'rule': None})
        assert preparation._finish(conn, r, p, _StubAdapter(), res1, None, n) == 'pending'
        assert preparation._finish(conn, r, p, _StubAdapter(), res2, None, n) == 'pending'
        assert preparation._finish(conn, r, p, _StubAdapter(), res3, None, n) == 'pending'
        prep = one(conn, 'select * from console_preparations where id=%s', (p['id'],))
        incidents = all_(conn, 'select * from ps5_cloud_incidents where preparation_id=%s', (p['id'],))

    assert prep['status'] == 'pending'
    assert len(incidents) == 3


def test_old_agent_without_cloud_rule_keeps_current_behavior(world):
    r, p = _setup_prepared_reservation(world, 'cloud_inc_old')
    n = timeutil.now()
    until = n + timedelta(minutes=10)

    with tx() as conn:
        for _ in range(3):
            assert preparation._finish(conn, r, p, _StubAdapter(), _cloud_res(until.timestamp()), None, n) == 'pending'
        prep = one(conn, 'select * from console_preparations where id=%s', (p['id'],))
        incidents = all_(conn, 'select * from ps5_cloud_incidents where preparation_id=%s', (p['id'],))

    assert prep['status'] == 'pending'
    assert incidents == []


def test_admin_cloud_incidents_endpoint_staff_only_and_lists_rows(world):
    r, p = _setup_prepared_reservation(world, 'cloud_inc_api')
    n = timeutil.now()
    until = n + timedelta(minutes=10)
    with tx() as conn:
        preparation._finish(
            conn, r, p, _StubAdapter(),
            _cloud_res(until.timestamp(), {'reason': 'palavra_bloqueada', 'rule': 'tela de sistema'}),
            None, n,
        )

    client_api = login(make_user('cloud_inc_client'))
    assert client_api.get('/admin/incidents/cloud').status_code == 403

    op_api, _ = admin_api('cloud_inc_op', role='operator')
    resp = op_api.get('/admin/incidents/cloud')
    assert resp.status_code == 200, resp.text
    rows = resp.json()
    assert len(rows) == 1
    assert rows[0]['reservation_code'] == r['code']
    assert rows[0]['console_name'] == world['console']['name']
    assert rows[0]['game_title'] == world['game']['title']
    assert rows[0]['reason'] == 'palavra_bloqueada'
    assert rows[0]['rule'] == 'tela de sistema'
    assert rows[0]['outcome'] == 'paused'
