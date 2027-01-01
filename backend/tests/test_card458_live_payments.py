import pytest
from psycopg.types.json import Jsonb

from app import worker
from app.config import settings
from app.core.db import insert, one, tx
from app.services import account_deletion, owner_payouts
from conftest import admin_api, at, login, make_user, pay, reserve
from test_repasses import _console_do_dono
from test_account_deletion import reservation as deletion_reservation, session as deletion_session, request as delete_account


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
    freeze(at(9, 8, 6))
    worker.tick()
    with tx() as conn:
        assert one(conn, 'select status from owner_payouts')['status'] == 'awaiting_manual'


def test_existing_simulated_payout_is_preserved_and_allows_live(world, freeze, monkeypatch):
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
    freeze(at(9, 8, 6))
    admin, _ = admin_api('card458_preserved_admin')
    assert admin.get('/admin/owner-payouts').json() == []
    assert len(admin.get('/admin/owner-payouts?view=test').json()) == 1
    assert admin.post(f"/admin/owner-payouts/{payout['id']}/mark-paid", json={}).status_code == 409
    monkeypatch.setattr(settings, 'payment_provider', 'mercadopago')
    monkeypatch.setattr(settings, 'mp_env', 'live')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    result = admin.put('/admin/settings/payments_live', json={'value': True, 'reason': 'ativação autorizada'})
    assert result.status_code == 200
    assert admin.post(f"/admin/owner-payouts/{payout['id']}/mark-paid", json={}).status_code == 409
    with tx() as conn:
        assert one(conn, 'select status,amount_cents from owner_payouts where id=%s', (payout['id'],)) == {
            'status': 'awaiting_manual', 'amount_cents': st['owner_cents']}


def test_test_only_obligations_do_not_block_deletion_or_show_as_due(world, freeze):
    owner = make_user('card458_deletion_owner', roles=('client', 'owner'))
    owner_api = _console_do_dono(world, owner)
    freeze(at(2, 8))
    player = login(make_user('card458_deletion_player'))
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
        codes = {item['code'] for item in account_deletion.impediments(conn, str(owner['id']))}
        assert not ({'settlements', 'payouts'} & codes)
    assert owner_api.get('/owner/dashboard').json()['totals']['pending_cents'] == 0
    assert owner_api.get('/owner/settlements').json() == []
    assert owner_api.get('/owner/payouts').json() == []
    with tx() as conn:
        conn.execute("update payments set provider='mercadopago',provider_environment=null where reservation_id=%s", (rid,))
        codes = {item['code'] for item in account_deletion.impediments(conn, str(owner['id']))}
        assert {'settlements', 'payouts'} <= codes
        assert one(conn, 'select status from owner_payouts where id=%s', (payout['id'],))['status'] == 'awaiting_manual'


def test_real_settlement_requires_known_payment_state(world, freeze):
    owner = make_user('card458_status_owner', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    freeze(at(2, 8))
    player = login(make_user('card458_status_player'))
    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    worker.tick()
    session = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{session['session_id']}/end").status_code == 200
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('payments_real_since',%s)", (Jsonb(at(2, 7).isoformat()),))
        for status, expected in [('pending', False), ('rejected', False), ('approved', True), ('refunded', True), ('charged_back', True)]:
            conn.execute("update payments set provider='mercadopago',provider_environment='live',created_at=%s,status=%s where reservation_id=%s", (at(2, 8), status, rid))
            result = one(conn, f'select {owner_payouts.REAL_SETTLEMENT} as real from owner_settlements st where reservation_id=%s', (rid,))
            assert result['real'] is expected


def test_account_deletion_preserves_simulated_financial_records(world):
    owner = make_user('card458_delete_owner', roles=('owner',))
    player = make_user('card458_delete_player')
    with tx() as conn:
        r = deletion_reservation(conn, world, player, owner=owner['id'])
        s = deletion_session(conn, r)
        payment = insert(conn, 'payments', {'reservation_id': r['id'], 'user_id': player['id'],
            'provider': 'simulated', 'status': 'approved', 'amount_cents': 100, 'idempotency_key': 'deletion-test'})
        st = insert(conn, 'owner_settlements', {'session_id': s['id'], 'reservation_id': r['id'],
            'owner_user_id': owner['id'], 'base_cents': 100, 'owner_share_bps': 5000,
            'owner_cents': 50, 'status': 'eligible'})
        payout = insert(conn, 'owner_payouts', {'settlement_id': st['id'], 'owner_user_id': owner['id'],
            'amount_cents': 50, 'status': 'awaiting_manual', 'scheduled_for': at(2, 8)})
    delete_account(owner)
    with tx() as conn:
        assert one(conn, 'select status from users where id=%s', (owner['id'],))['status'] == 'deleted'
        assert one(conn, 'select status from owner_payouts where id=%s', (payout['id'],))['status'] == 'awaiting_manual'
        assert one(conn, 'select status from owner_settlements where id=%s', (st['id'],))['status'] == 'eligible'
        assert one(conn, 'select status from payments where id=%s', (payment['id'],))['status'] == 'approved'


def test_reports_include_reservations_without_payment_in_separate_view(world, freeze):
    freeze(at(2, 8))
    admin, _ = admin_api('card458_unpaid_admin')
    with tx() as conn:
        insert(conn, 'coupons', {'code': 'SEM_PAGAMENTO', 'discount_type': 'percent', 'discount_value': 100})
    player = login(make_user('card458_unpaid_player'))
    reservation = reserve(player, world, 10, 'scheduled', at(2, 9), coupon_code='SEM_PAGAMENTO').json()
    checkout = player.post(f"/reservations/{reservation['id']}/checkout", json={'method': 'pix'})
    assert checkout.status_code == 200 and checkout.json()['free'] is True
    with tx() as conn:
        assert one(conn, 'select count(*) n from payments where reservation_id=%s', (reservation['id'],))['n'] == 0
        # created_at é clock real do PostgreSQL; o cenário usa o relógio congelado.
        conn.execute('update reservations set created_at=%s where id=%s', (at(2, 8), reservation['id']))
    query = {'kind': 'reservations', 'date_from': at(1, 0).isoformat(), 'date_to': at(3, 0).isoformat(), 'view': 'unpaid'}
    exported = admin.get('/admin/reports/export.csv', params=query)
    assert exported.status_code == 200 and reservation['code'] in exported.text
    freeze(at(2, 8, 1))
    overview = admin.get('/admin/overview', params={'view': 'unpaid'})
    assert overview.status_code == 200 and overview.json()['kpis']['minutes_sold_month'] == 10
    freeze(at(2, 9))
    worker.tick()
    joined = player.post(f"/reservations/{reservation['id']}/join", json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text
    bounds = {'date_from': at(1, 0).isoformat(), 'date_to': at(3, 0).isoformat(), 'view': 'unpaid'}
    summary = admin.get('/admin/reports/summary', params=bounds)
    assert summary.status_code == 200 and summary.json()['sessions'] == 1
    sessions = admin.get('/admin/reports/export.csv', params={'kind': 'sessions', **bounds})
    assert sessions.status_code == 200 and 'card458_unpaid_player' in sessions.text


@pytest.mark.parametrize('days', [None, 7])
def test_unknown_origin_obligations_stay_visible_to_admin(world, days):
    """Sem pagamento (cupom integral antigo) ou Mercado Pago sem ambiente: nem real, nem teste."""
    owner = make_user('card458_unknown_owner', roles=('owner',))
    player = make_user('card458_unknown_player')
    with tx() as conn:
        payouts, orphans = [], []
        for case, with_payout in [('free', True), ('legacy', True), ('free', False), ('legacy', False)]:
            r = deletion_reservation(conn, world, player, owner=owner['id'])
            conn.execute('update reservations set owner_payout_days=%s where id=%s', (days, r['id']))
            s = deletion_session(conn, r)
            if case == 'legacy':
                insert(conn, 'payments', {'reservation_id': r['id'], 'user_id': player['id'], 'provider': 'mercadopago',
                    'status': 'approved', 'amount_cents': 100, 'idempotency_key': f"legacy-{r['id']}"})
            st = insert(conn, 'owner_settlements', {'session_id': s['id'], 'reservation_id': r['id'],
                'owner_user_id': owner['id'], 'base_cents': 100, 'owner_share_bps': 5000,
                'owner_cents': 50, 'status': 'eligible'})
            if with_payout:
                payouts.append(str(insert(conn, 'owner_payouts', {'settlement_id': st['id'], 'owner_user_id': owner['id'],
                    'amount_cents': 50, 'status': 'awaiting_manual', 'scheduled_for': at(2, 8)})['id']))
            else:
                orphans.append(str(st['id']))
    admin, _ = admin_api('card458_unknown_admin')
    assert admin.get('/admin/owner-payouts').json() == []
    assert admin.get('/admin/owner-payouts?view=test').json() == []
    assert sorted(x['id'] for x in admin.get('/admin/owner-payouts?view=check').json()) == sorted(payouts)
    reviews = admin.get('/admin/owner-payouts/review').json()
    assert sorted(x['id'] for x in reviews) == sorted(orphans)
    assert all(x['hold_reason'] for x in reviews)
    for pid in payouts:
        assert admin.post(f'/admin/owner-payouts/{pid}/mark-paid', json={}).status_code == 409
