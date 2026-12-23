"""Card 503 (A2): sem o Financeiro, admin e operador não recebem valor nenhum; com ele, admin e superadmin recebem."""
import json
import re

from psycopg.types.json import Jsonb

from app.core.db import insert, one, tx
from conftest import admin_api, at, login, make_user, pay, reserve

MONEY = re.compile(r'"[a-z_]*(_cents[a-z_]*|_bps|amount|price|discount_value|rate_unit|checkout_url)"\s*:|R\$\s*\d')


def _sem_financeiro(username, role):
    api, user = admin_api(username=username, role=role)
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': user['id'], 'overrides': Jsonb({'menu:financeiro': False})})
    return api


def _money(response):
    assert response.status_code == 200, response.text
    return MONEY.search(json.dumps(response.json(), ensure_ascii=False))


def _cenario(world, freeze):
    freeze(at(2, 8))
    client = make_user('jogador_a2f')
    player = login(client)
    rid = reserve(player, world, 10, 'scheduled', at(2, 9)).json()['id']
    assert pay(player, rid).status_code == 200
    owner = make_user('dono_a2f', roles=('client', 'owner'))
    cid = world['console']['id']
    with tx() as conn:
        conn.execute('update reservations set resolution_notes=%s where id=%s', ('Estorno de R$ 12,00 solicitado.', rid))
        conn.execute('update consoles set owner_user_id=%s, owner_review_status=%s, owner_pending=%s::jsonb where id=%s',
                     (owner['id'], 'submitted', json.dumps({'rate': {'rate_unit': 'minute', 'rate_cents': 321,
                                                                     'min_minutes': 10, 'max_minutes': 60}}), cid))
        insert(conn, 'coupons', {'code': 'A2FIN', 'discount_type': 'fixed', 'discount_value': 500})
        insert(conn, 'service_incidents', {'console_id': cid, 'kind': 'other', 'description': 'Teste',
                                           'compensation_notes': 'Devolvido R$ 7,00', 'owner_approved_cents': 700})
    return player, client, rid


def test_rotas_sem_financeiro_e_com_financeiro(world, freeze):
    player, client, rid = _cenario(world, freeze)
    cid = world['console']['id']
    hidden = _sem_financeiro('admin_sem', 'admin')
    operator, _ = admin_api(username='operador_a2f', role='operator')
    boss, _ = admin_api(username='admin_com', role='admin')
    root, _ = admin_api(username='super_com', role='superadmin')

    staff_paths = ['/admin/packages', '/admin/packages/owner-rates', '/admin/coupons', '/admin/reservations',
                   '/admin/reservations?paged=true', '/admin/incidents?open_only=false', f'/admin/consoles/{cid}',
                   f'/admin/consoles/{cid}/maintenance-preview', f'/reservations/{rid}']
    admin_paths = [f"/admin/users/{client['id']}", '/admin/audit?limit=1000', '/admin/settings', '/admin/owner-reviews']

    for path in staff_paths:
        assert not _money(operator.get(path)), (path, _money(operator.get(path)))
    for path in staff_paths + admin_paths:
        found = _money(hidden.get(path))
        assert not found, (path, found)
    for path in staff_paths + admin_paths:
        if path.startswith(f'/admin/consoles/{cid}') and not path.endswith('preview'):
            continue  # a visão do console não traz valor para ninguém
        assert _money(boss.get(path)), path
        assert _money(root.get(path)), path
    assert _money(player.get(f'/reservations/{rid}'))  # o dono da reserva continua vendo


def test_telas_so_de_dinheiro(world):
    hidden = _sem_financeiro('admin_sem2', 'admin')
    boss, _ = admin_api(username='admin_com2', role='admin')
    for path in ('/admin/owner-payouts', '/admin/owner-payouts/review', '/admin/owner-payouts/review/decisions',
                 '/admin/payment-lab/providers', '/admin/payment-lab/simulations'):
        assert hidden.get(path).status_code == 403, path
        assert boss.get(path).status_code == 200, path
    body = {'provider': 'mercadopago', 'method': 'pix', 'amount_cents': 1000}
    assert hidden.post('/admin/payment-lab/simulations', json=body).status_code == 403
    assert hidden.delete('/admin/payment-lab/simulations').status_code == 403
    assert hidden.post('/admin/owner-payouts/00000000-0000-0000-0000-000000000000/mark-paid', json={}).status_code == 403
    for path in ('/admin/payments', '/admin/reports/summary', '/admin/refunds', '/admin/streamers'):
        assert hidden.get(path).status_code == 403, path


def test_respostas_de_escrita(world):
    hidden = _sem_financeiro('admin_sem3', 'admin')
    created = hidden.post('/admin/coupons', json={'code': 'A2NOVO', 'discount_type': 'fixed', 'discount_value': 300})
    assert created.status_code == 201, created.text
    assert 'discount_value' not in created.json() and created.json()['code'] == 'A2NOVO'
    package = hidden.post('/admin/packages', json={'name': 'Pacote A2', 'minutes': 30, 'price_cents': 1500})
    assert package.status_code == 201, package.text
    assert 'price_cents' not in package.json()
    patched = hidden.patch(f"/admin/packages/{package.json()['id']}", json={'active': False})
    assert patched.status_code == 200 and 'price_cents' not in patched.json()
    with tx() as conn:
        assert one(conn, 'select price_cents from price_packages where id=%s', (package.json()['id'],))['price_cents'] == 1500


def test_recusa_de_cupom_nao_revela_o_limite(world):
    hidden = _sem_financeiro('admin_sem4', 'admin')
    boss, _ = admin_api(username='admin_com4', role='admin')
    for code, kind, value in (('A2ALTO', 'fixed', 10_000_000), ('A2PERC', 'percent', 100)):
        body = {'code': code, 'discount_type': kind, 'discount_value': value}
        refused = hidden.post('/admin/coupons', json=body)
        assert refused.status_code == 422, refused.text
        assert not re.search(r'R\$|\d+\s*%', refused.text), refused.text
        detailed = boss.post('/admin/coupons', json=body)
        assert detailed.status_code == 422 and re.search(r'R\$|\d+%', detailed.text), detailed.text


def test_edicao_pendencias_visao_geral_e_demais_recusas(world, freeze):
    _, _, _ = _cenario(world, freeze)
    hidden = _sem_financeiro('super_sem', 'superadmin')
    root, _ = admin_api(username='super_com5', role='superadmin')
    with tx() as conn:
        coupon = one(conn, "select id from coupons where code='A2FIN'")['id']
        conn.execute("update service_incidents set description='Cobrado R$ 9,00', resolved_at=null, started_at=%s", (at(2, 8),))
    patched = hidden.patch(f'/admin/coupons/{coupon}', json={'description': 'Ajuste'})
    assert patched.status_code == 200 and 'discount_value' not in patched.json(), patched.text
    assert root.patch(f'/admin/coupons/{coupon}', json={'description': 'Ajuste 2'}).json()['discount_value'] == 500
    assert not _money(hidden.get('/admin/overview'))
    assert _money(root.get('/admin/overview'))
    sid = '00000000-0000-0000-0000-000000000000'
    decision = {'reason': 'Conferido', 'expected_version': 1, 'idempotency_key': 'a2-decisao-1'}
    for action in ('release', 'reject'):
        assert hidden.post(f'/admin/owner-payouts/review/{sid}/{action}', json=decision).status_code == 403
        assert root.post(f'/admin/owner-payouts/review/{sid}/{action}', json=decision).status_code != 403
    assert hidden.post(f'/admin/payment-lab/simulations/{sid}/actions', json={'action': 'approve'}).status_code == 403
    assert root.post(f'/admin/owner-payouts/{sid}/mark-paid', json={}).status_code != 403
