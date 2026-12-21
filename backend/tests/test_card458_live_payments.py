from psycopg.types.json import Jsonb

from app import worker
from app.config import settings
from app.core.db import insert, one, tx
from conftest import admin_api, at, login, make_user, pay, reserve
from test_repasses import _console_do_dono


def test_live_gate_requires_ready_environment_and_no_test_reservations(world, freeze, monkeypatch):
    freeze(at(2, 8))
    admin, _ = admin_api('card458_guard')
    assert admin.get('/admin/settings').json()['values']['payments_live'] is False
    assert admin.put('/admin/settings/payments_live', json={'value': True, 'reason': 'ativação autorizada'}).status_code == 409
    monkeypatch.setattr(settings, 'payment_provider', 'mercadopago')
    monkeypatch.setattr(settings, 'mp_env', 'live')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    assert admin.put('/admin/settings/payments_live', json={'value': True, 'reason': ''}).status_code == 422
    player = login(make_user('card458_guard_player'))
    reservation = reserve(player, world, 10, 'scheduled', at(2, 9)).json()
    response = admin.put('/admin/settings/payments_live', json={'value': True, 'reason': 'ativação autorizada'})
    assert response.status_code == 409 and response.json()['code'] == 'payments_test_open'
    with tx() as conn:
        conn.execute("update reservations set status='expired' where id=%s", (reservation['id'],))
    assert admin.put('/admin/settings/payments_live', json={'value': True, 'reason': 'ativação autorizada'}).status_code == 200
    state = admin.get('/admin/settings').json()['values']
    assert state['payments_live'] is True and state['payments_real_since']
    assert admin.put('/admin/settings/payments_real_since', json={'value': '', 'reason': 'teste'}).status_code == 403
    assert admin.put('/admin/settings/payments_live', json={'value': False, 'reason': 'encerrar teste'}).status_code == 200


def test_report_separates_real_and_test_payments(world, freeze):
    freeze(at(2, 8))
    admin, _ = admin_api('card458_reports')
    player = login(make_user('card458_reports_player'))
    rid = reserve(player, world, 10, 'scheduled', at(2, 9)).json()['id']
    assert pay(player, rid).status_code == 200
    with tx() as conn:
        original = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        conn.execute("update payments set provider='mercadopago',provider_environment='live',created_at=%s where id=%s", (at(2, 8), original['id']))
        insert(conn, 'payments', {'reservation_id': rid, 'user_id': original['user_id'], 'provider': 'simulated',
            'method': 'pix', 'status': 'approved', 'amount_cents': 123, 'idempotency_key': f'test-{rid}',
            'is_duplicate': True, 'created_at': at(2, 8), 'approved_at': at(2, 8)})
        conn.execute("insert into global_settings(key,value) values ('payments_real_since',%s)", (Jsonb(at(2, 7).isoformat()),))
    query = f"date_from={at(2, 0).isoformat()}&date_to={at(3, 0).isoformat()}"
    real = admin.get(f'/admin/reports/summary?{query}')
    test = admin.get(f'/admin/reports/summary?{query}&view=test')
    assert real.status_code == test.status_code == 200, (real.text, test.text)
    assert real.json()['gross_cents'] == original['amount_cents']
    assert test.json()['gross_cents'] == 123
    assert len(admin.get('/admin/payments').json()) == 1
    assert len(admin.get('/admin/payments?view=test').json()) == 1
    assert admin.get('/admin/payments').json()[0]['provider'] == 'mercadopago'
    assert admin.get('/admin/payments?view=test').json()[0]['provider'] == 'simulated'


def test_payout_requires_real_origin_and_24_hours(world, freeze):
    owner = make_user('card458_owner', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    freeze(at(2, 8))
    player = login(make_user('card458_payout_player'))
    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    worker.tick()
    session = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{session['session_id']}/end").status_code == 200
    freeze(at(3, 8, 6))
    worker.tick()
    with tx() as conn:
        assert one(conn, 'select count(*) n from owner_payouts')['n'] == 0
        conn.execute("update payments set provider='mercadopago',provider_environment='live',created_at=%s where reservation_id=%s", (at(2, 8), rid))
        conn.execute("insert into global_settings(key,value) values ('payments_real_since',%s)", (Jsonb(at(2, 7).isoformat()),))
    freeze(at(3, 8, 4))
    worker.tick()
    with tx() as conn:
        assert one(conn, 'select count(*) n from owner_payouts')['n'] == 0
    freeze(at(3, 8, 6))
    worker.tick()
    with tx() as conn:
        assert one(conn, 'select status from owner_payouts')['status'] == 'awaiting_manual'


def test_existing_simulated_payout_is_preserved_and_blocks_live(world, freeze, monkeypatch):
    owner = make_user('card458_preserved_owner', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    freeze(at(2, 8))
    player = login(make_user('card458_preserved_player'))
    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    worker.tick()
    session = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{session['session_id']}/end").status_code == 200
    with tx() as conn:
        st = one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))
        payout = insert(conn, 'owner_payouts', {'settlement_id': st['id'], 'owner_user_id': owner['id'],
            'amount_cents': st['owner_cents'], 'status': 'awaiting_manual', 'scheduled_for': at(2, 8, 5)})
    freeze(at(3, 8, 6))
    worker.tick()
    with tx() as conn:
        assert one(conn, 'select status,amount_cents from owner_payouts where id=%s', (payout['id'],)) == {
            'status': 'awaiting_manual', 'amount_cents': st['owner_cents']}
    admin, _ = admin_api('card458_preserved_admin')
    assert admin.get('/admin/owner-payouts').json() == []
    assert len(admin.get('/admin/owner-payouts?view=test').json()) == 1
    assert admin.post(f"/admin/owner-payouts/{payout['id']}/mark-paid", json={}).status_code == 409
    monkeypatch.setattr(settings, 'payment_provider', 'mercadopago')
    monkeypatch.setattr(settings, 'mp_env', 'live')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    result = admin.put('/admin/settings/payments_live', json={'value': True, 'reason': 'ativação autorizada'})
    assert result.status_code == 409 and result.json()['code'] == 'payments_test_open'
