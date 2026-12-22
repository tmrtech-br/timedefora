"""Card 480: trocar credenciais com pagamentos/estornos pendentes exige aviso e confirmação."""
from types import SimpleNamespace

from app.core.db import one, tx
from app.services import payments

from conftest import admin_api, at, login, make_user, pay, reserve
from test_card477_payment_routes import configured, next_code  # noqa: F401

URL = '/admin/settings/payment-account'


def _pendencias(world, freeze):
    freeze(at(2, 7))
    api = login(make_user('pend480'))
    rid = reserve(api, world, 30, mode='scheduled', start_at=at(2, 9)).json()['id']
    assert pay(api, rid).status_code == 200
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        payments._request_refund(conn, p['id'], p['amount_cents'], 'Pendente', None)
        conn.execute("update payments set provider='mercadopago' where id=%s", (p['id'],))
    other = login(make_user('pend480b'))
    rid2 = reserve(other, world, 30, mode='scheduled', start_at=at(2, 9, 30)).json()['id']
    with tx() as conn:
        conn.execute('''insert into payments(reservation_id, user_id, provider, method, amount_cents, status, idempotency_key)
                        select id, user_id, 'mercadopago', 'pix', total_cents, 'pending', 'pend480' from reservations where id=%s''',
                     (rid2,))


def test_lista_pendencias_somente_para_superadmin(world, freeze, request):
    _pendencias(world, freeze)
    request.getfixturevalue('configured')
    api, _ = admin_api('card480_super')
    r = api.get(URL + '/pendencies')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['pending_payments'] == 1 and body['open_refunds'] == 1
    assert sorted(i['kind'] for i in body['items']) == ['payment', 'refund']
    assert all(i['reservation_code'] and i['amount_cents'] > 0 for i in body['items'])
    ordinary, _ = admin_api('card480_admin', role='admin')
    assert ordinary.get(URL + '/pendencies').status_code == 403


def test_troca_exige_confirmacao_e_nao_gasta_o_codigo(world, freeze, request, monkeypatch):
    _pendencias(world, freeze)
    request.getfixturevalue('configured')
    api, user = admin_api('card480_put')
    monkeypatch.setattr('app.routers.admin.httpx.get',
                        lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: {'tags': ['test_user']}))
    body = {'environment': 'test', 'access_token': 'fake-test-token', 'totp_code': next_code(user),
            'reason': 'Troca de conta'}
    r = api.put(URL, json=body)
    assert r.status_code == 409 and r.json()['code'] == 'payment_pending_confirmation_required', r.text
    assert api.put(URL, json={**body, 'confirm_pending': True}).status_code == 200
