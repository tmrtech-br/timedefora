from app.core.db import one, tx
from app.services import payments

from conftest import login, make_user, pay, reserve


def _paid(api, world):
    reservation = reserve(api, world, 30).json()
    pay(api, reservation['id'])
    with tx() as conn:
        return one(conn, "select id, amount_cents from payments where reservation_id=%s and status='approved'",
                   (reservation['id'],))


def _refund(payment, amount_cents):
    with tx() as conn:
        payments.create_refund(conn, payment['id'], amount_cents, 'teste', None)


def test_total_gasto_nao_fica_negativo_apos_reembolso_total(world, monkeypatch):
    from app.services.payment_providers import SimulatedProvider

    api = login(make_user('reembolsado'))
    payment = _paid(api, world)
    assert api.get('/me/stats').json()['total_spent_cents'] == payment['amount_cents']

    original = SimulatedProvider.refund

    def refund(provider, provider_id, amount, key):
        with tx() as conn:
            assert one(conn, 'select status from payments where id=%s for update nowait', (payment['id'],))
            assert one(conn, 'select status from refunds where payment_id=%s', (payment['id'],)) == {'status': 'processing'}
        return original(provider, provider_id, amount, key)

    monkeypatch.setattr(SimulatedProvider, 'refund', refund)

    _refund(payment, payment['amount_cents'])

    assert api.get('/me/stats').json()['total_spent_cents'] == 0


def test_total_gasto_desconta_so_a_parte_reembolsada(world):
    api = login(make_user('reembolso_parcial'))
    payment = _paid(api, world)

    _refund(payment, 100)

    assert api.get('/me/stats').json()['total_spent_cents'] == payment['amount_cents'] - 100
