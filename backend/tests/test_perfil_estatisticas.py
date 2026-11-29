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


def test_total_gasto_nao_fica_negativo_apos_reembolso_total(world):
    api = login(make_user('reembolsado'))
    payment = _paid(api, world)
    assert api.get('/me/stats').json()['total_spent_cents'] == payment['amount_cents']

    _refund(payment, payment['amount_cents'])

    assert api.get('/me/stats').json()['total_spent_cents'] == 0


def test_total_gasto_desconta_so_a_parte_reembolsada(world):
    api = login(make_user('reembolso_parcial'))
    payment = _paid(api, world)

    _refund(payment, 100)

    assert api.get('/me/stats').json()['total_spent_cents'] == payment['amount_cents'] - 100
