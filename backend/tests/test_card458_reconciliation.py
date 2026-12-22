from app.config import settings
from app.core.db import one, tx
from app.services import payments
from app.services.payment_providers import MercadoPagoProvider, ProviderPayment
from conftest import at, login, make_user, reserve, pay
from pathlib import Path


def test_lost_approved_notification_is_recovered(world, freeze, monkeypatch):
    freeze(at(2, 8))
    api = login(make_user('card458'))
    reservation = reserve(api, world, 30, 'scheduled', at(2, 9)).json()
    pid = api.post(f"/reservations/{reservation['id']}/checkout", json={'method': 'pix'}).json()['payment_id']
    with tx() as conn:
        conn.execute("update payments set provider='mercadopago', created_at=%s where id=%s", (at(2, 8), pid))
        amount = one(conn, 'select amount_cents from payments where id=%s', (pid,))['amount_cents']
    info = ProviderPayment('mp-458', 'pending', '', pid, amount, 'pix')
    monkeypatch.setattr(MercadoPagoProvider, 'get_payment', lambda self, value: info)
    monkeypatch.setattr(MercadoPagoProvider, 'search_payment_ids', lambda self, ref: ['mp-458'])
    monkeypatch.setattr(settings, 'payment_provider', 'mercadopago')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    assert payments.process_mp_notification('mp-458') == 'pending'
    with tx() as conn:
        assert one(conn, 'select provider_payment_id from payments where id=%s', (pid,))['provider_payment_id'] == 'mp-458'
        conn.execute('update payments set provider_payment_id=null where id=%s', (pid,))
    info.status = 'approved'
    info.approved_at = at(2, 8, 1)
    freeze(at(2, 8, 3))
    with tx() as conn:
        pending = one(conn, 'select id, status, provider_payment_id, updated_at from payments where id=%s', (pid,))
    assert payments.reconcile_pending() == 1, pending
    assert payments.reconcile_pending() == 0
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (reservation['id'],))['status'] == 'confirmed'
        assert one(conn, 'select count(*) n from refunds where payment_id=%s', (pid,))['n'] == 0


def _switch_on():
    with tx() as conn:
        conn.execute("insert into global_settings(key, value) values ('payments_live', 'true')")


def test_existing_live_checkout_is_blocked(world, freeze, monkeypatch):
    freeze(at(2, 8))
    api = login(make_user('card458_live'))
    reservation = reserve(api, world, 30, 'scheduled', at(2, 9)).json()
    url = f"/reservations/{reservation['id']}/checkout"
    pid = api.post(url, json={'method': 'pix'}).json()['payment_id']
    with tx() as conn:
        conn.execute("update payments set provider='mercadopago' where id=%s", (pid,))
    monkeypatch.setattr(settings, 'mp_env', 'live')
    response = api.post(url, json={'method': 'pix'})   # desligado: não abre simulado sobre cobrança real
    assert response.status_code == 409
    assert response.json()['code'] == 'real_checkout_open'
    _switch_on()
    monkeypatch.setattr(settings, 'mp_env', 'test')
    response = api.post(url, json={'method': 'pix'})   # ligado sem credencial Real
    assert response.status_code == 503
    assert response.json()['code'] == 'mp_live_disabled'


def test_checkout_with_unknown_environment_cannot_be_reused(world, freeze, monkeypatch):
    freeze(at(2, 8))
    api = login(make_user('card458_unknown'))
    reservation = reserve(api, world, 30, 'scheduled', at(2, 9)).json()
    url = f"/reservations/{reservation['id']}/checkout"
    pid = api.post(url, json={'method': 'pix'}).json()['payment_id']
    with tx() as conn:
        conn.execute("update payments set provider='mercadopago' where id=%s", (pid,))
    _switch_on()
    monkeypatch.setattr(settings, 'mp_env', 'live')
    response = api.post(url, json={'method': 'pix'})
    assert response.status_code == 409
    assert response.json()['code'] == 'mp_environment_mismatch'


def test_rejected_attempt_then_approval_and_multiple_approvals(world, freeze, monkeypatch):
    freeze(at(2, 8))
    api = login(make_user('card458_multiple'))
    r = reserve(api, world, 30, 'scheduled', at(2, 9)).json()
    pid = api.post(f"/reservations/{r['id']}/checkout", json={'method': 'pix'}).json()['payment_id']
    with tx() as conn:
        conn.execute("update payments set provider='mercadopago' where id=%s", (pid,))
        amount = one(conn, 'select amount_cents from payments where id=%s', (pid,))['amount_cents']
    infos = {'rejected': ProviderPayment('rejected', 'rejected', '', pid, amount, 'pix')}
    monkeypatch.setattr(MercadoPagoProvider, 'search_payment_ids', lambda self, ref: list(infos))
    monkeypatch.setattr(MercadoPagoProvider, 'get_payment', lambda self, value: infos[value])
    with tx() as conn:
        row = one(conn, 'select id,status,provider_payment_id from payments where id=%s', (pid,))
    assert payments.reconcile_payment(row) == 'rejected'
    infos['approved'] = ProviderPayment('approved', 'approved', '', pid, amount, 'pix', at(2, 8))
    with tx() as conn:
        row = one(conn, 'select id,status,provider_payment_id from payments where id=%s', (pid,))
    assert payments.reconcile_payment(row) == 'approved'
    infos['approved2'] = ProviderPayment('approved2', 'approved', '', pid, amount, 'pix', at(2, 8))
    alerts = []
    monkeypatch.setattr(payments.preparation, 'notify_staff', lambda *args, **kwargs: alerts.append(kwargs))
    with tx() as conn:
        row = one(conn, 'select id,status,provider_payment_id from payments where id=%s', (pid,))
    assert payments.reconcile_payment(row) == 'approved'
    assert len(alerts) == 1
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (r['id'],))['status'] == 'confirmed'


def test_expired_occupied_slot_requests_refund(world, freeze, monkeypatch):
    freeze(at(2, 8))
    a = login(make_user('card458_expired'))
    r = reserve(a, world, 30, 'scheduled', at(2, 9)).json()
    pid = a.post(f"/reservations/{r['id']}/checkout", json={'method': 'pix'}).json()['payment_id']
    with tx() as conn:
        conn.execute("update payments set provider='mercadopago' where id=%s", (pid,))
        amount = one(conn, 'select amount_cents from payments where id=%s', (pid,))['amount_cents']
    freeze(at(2, 8, 10))
    b = login(make_user('card458_other'))
    other = reserve(b, world, 30, 'scheduled', at(2, 9)).json()
    pay(b, other['id'])
    info = ProviderPayment('late', 'approved', '', pid, amount, 'pix', at(2, 8, 1))
    monkeypatch.setattr(MercadoPagoProvider, 'search_payment_ids', lambda self, ref: ['late'])
    monkeypatch.setattr(MercadoPagoProvider, 'get_payment', lambda self, value: info)
    monkeypatch.setattr(MercadoPagoProvider, 'refund', lambda self, *args: 'mock-refund')
    with tx() as conn:
        row = one(conn, 'select id,status,provider_payment_id from payments where id=%s', (pid,))
    assert payments.reconcile_payment(row) == 'approved'
    with tx() as conn:
        assert one(conn, 'select status from refunds where payment_id=%s', (pid,))['status'] == 'completed'
        assert one(conn, 'select status from reservations where id=%s', (other['id'],))['status'] == 'confirmed'


def test_expired_old_attempts_do_not_consume_worker_batch(world, freeze, monkeypatch):
    freeze(at(2, 8))
    api = login(make_user('card458_batch'))
    r = reserve(api, world, 30, 'scheduled', at(2, 9)).json()
    pid = api.post(f"/reservations/{r['id']}/checkout", json={'method': 'pix'}).json()['payment_id']
    with tx() as conn:
        conn.execute("update payments set provider='mercadopago',created_at=%s where id=%s", (at(2, 8), pid))
        conn.execute('''insert into payments(reservation_id,user_id,provider,method,status,amount_cents,idempotency_key,created_at,expires_at)
            select reservation_id,user_id,'mercadopago',method,'expired',amount_cents,'old-' || n,
                   %s::timestamptz - interval '4 days', %s::timestamptz - interval '3 days'
            from payments cross join generate_series(1,25) n where id=%s''', (at(2, 8), at(2, 8), pid))
    seen = []
    monkeypatch.setattr(settings, 'payment_provider', 'mercadopago')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    monkeypatch.setattr(payments, 'reconcile_payment', lambda row: seen.append(str(row['id'])))
    freeze(at(2, 8, 3))
    assert payments.reconcile_pending() == 1
    assert seen == [pid]
    assert payments.reconcile_pending() == 0


def test_migration_is_idempotent_and_validated():
    sql = (Path(__file__).resolve().parents[1] / 'migrations' / '119_payment_environment.sql').read_text(encoding='utf-8')
    with tx() as conn:
        conn.execute(sql)
        conn.execute(sql)
        assert one(conn, "select convalidated from pg_constraint where conrelid='public.payments'::regclass and conname='payments_provider_environment_check'")['convalidated']
