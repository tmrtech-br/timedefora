import pytest

from app.config import settings
from app.core.db import one, tx
from app.services import payments
from app.services.payment_providers import MercadoPagoProvider, ProviderPayment
from conftest import at, login, make_user, reserve


@pytest.fixture
def controlled_updated_at():
    with tx() as conn:
        conn.execute('''create or replace function public.set_updated_at() returns trigger
                        language plpgsql as $$ begin new.updated_at := public.clock_timestamp(); return new; end $$''')
    yield
    with tx() as conn:
        conn.execute('''create or replace function public.set_updated_at() returns trigger
                        language plpgsql as $$ begin new.updated_at := now(); return new; end $$''')


def test_lost_approved_notification_is_recovered(world, freeze, monkeypatch, controlled_updated_at):
    freeze(at(2, 8))
    api = login(make_user('card458'))
    reservation = reserve(api, world, 30, 'scheduled', at(2, 9)).json()
    pid = api.post(f"/reservations/{reservation['id']}/checkout", json={'method': 'pix'}).json()['payment_id']
    with tx() as conn:
        conn.execute("update payments set provider='mercadopago' where id=%s", (pid,))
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


def test_existing_live_checkout_is_blocked(world, freeze, monkeypatch):
    freeze(at(2, 8))
    api = login(make_user('card458_live'))
    reservation = reserve(api, world, 30, 'scheduled', at(2, 9)).json()
    url = f"/reservations/{reservation['id']}/checkout"
    pid = api.post(url, json={'method': 'pix'}).json()['payment_id']
    with tx() as conn:
        conn.execute("update payments set provider='mercadopago' where id=%s", (pid,))
    monkeypatch.setattr(settings, 'mp_env', 'live')
    response = api.post(url, json={'method': 'pix'})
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
    monkeypatch.setattr(settings, 'mp_env', 'test')
    response = api.post(url, json={'method': 'pix'})
    assert response.status_code == 409
    assert response.json()['code'] == 'mp_environment_mismatch'
