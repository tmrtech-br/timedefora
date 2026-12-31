"""Card 659, pacote 2: a tela sabe quem cobra antes do clique e o histórico marca cobrança de teste."""
from psycopg.types.json import Jsonb

from app.core.db import one, tx
from app.services import payments, preparation
from conftest import admin_api, at, login, make_user, pay, reserve
from test_card597_stripe import booking, checkout, pay_row, paid, started, stripe, use_stripe  # noqa: F401


def provider_of(api, rid):
    return api.get(f'/reservations/{rid}').json().get('checkout_provider')


def test_simulated_before_and_after_the_click(world, freeze):
    user, api, rid = booking(world, freeze, 'card659_sim')
    assert provider_of(api, rid) == {'name': 'simulated', 'environment': 'test'}
    assert pay(api, rid).status_code == 200
    [row] = api.get('/me/payments').json()
    assert row['provider'] == 'simulated' and row['provider_environment'] is None
    # Fora de "aguardando pagamento" não há cobrança a anunciar.
    assert provider_of(api, rid) is None


def test_stripe_test_list(world, freeze, stripe, monkeypatch):
    user, api, rid = booking(world, freeze, 'card659_stripe')
    use_stripe(user, monkeypatch=monkeypatch)
    assert provider_of(api, rid) == {'name': 'stripe', 'environment': 'test'}
    assert stripe.calls == []   # só leitura: nada sai para o Stripe
    assert checkout(api, rid).status_code == 200
    [row] = api.get('/me/payments').json()
    assert row['provider'] == 'stripe' and row['provider_environment'] == 'test'


def test_mercado_pago_when_live_even_for_the_stripe_list(world, freeze, stripe, monkeypatch):
    user, api, rid = booking(world, freeze, 'card659_mp')
    use_stripe(user, monkeypatch=monkeypatch)
    with tx() as conn:
        conn.execute("""insert into global_settings(key,value) values ('payments_live', %s)
                        on conflict (key) do update set value=excluded.value""", (Jsonb(True),))
    assert provider_of(api, rid) == {'name': 'mercadopago', 'environment': 'live'}


def test_not_disclosed_for_another_persons_reservation(world, freeze):
    user, api, rid = booking(world, freeze, 'card659_owner')
    assert 'checkout_provider' not in admin_api()[0].get(f'/reservations/{rid}').json()


def test_retry_notice_names_stripe(world, freeze, stripe, monkeypatch):
    _, api, rid, row = started(world, freeze, monkeypatch, stripe, 'card659_retry')
    paid(stripe, row)
    with tx() as conn:
        payments.apply_status(conn, row['id'], 'approved', 'webhook', provider_payment_id='pi_1',
                              amount_cents=row['amount_cents'], method='pix')
    notices = []
    monkeypatch.setattr(preparation, 'notify_staff', lambda conn, event, variables, **kw: notices.append(variables))
    with tx() as conn:
        refund = payments._request_refund(conn, row['id'], row['amount_cents'], 'Indisponível', None)
        conn.execute("update refunds set status='processing', attempt_until=clock_timestamp()+interval '5 minutes' where id=%s",
                     (refund['id'],))
        payments.resolve_pending_refund_reservation(conn, one(conn, 'select * from reservations where id=%s', (rid,)))
    [detail] = [n['detalhe'] for n in notices]
    assert 'queda do Stripe' in detail and 'Mercado Pago' not in detail
