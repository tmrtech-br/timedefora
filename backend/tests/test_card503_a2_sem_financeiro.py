"""Card 503 (A2): sem o Financeiro, admin e operador não recebem valor nenhum; superadmin (sempre) e admin com Financeiro recebem."""
import json
import re
from urllib.parse import quote

from psycopg.types.json import Jsonb

from app.core.db import insert, one, tx
from app.services import ai_chat
from conftest import admin_api, at, login, make_user, pay, reserve
from test_ai_assist import _liga
from test_card480_troca_com_pendencias import _pendencias

MONEY = re.compile(r'"[a-z_]*(_cents[a-z_]*|_bps|amount|price|discount_value|rate_unit|checkout_url)"\s*:|R\$\s*\d')


def _sem_financeiro(username, role):
    api, user = admin_api(username=username, role=role)
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': user['id'], 'overrides': Jsonb({'menu:financeiro': False})})
    return api


def _money(response):
    assert response.status_code in (200, 201), response.text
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
    super_sem = _sem_financeiro('super_sem_rotas', 'superadmin')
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
        assert _money(super_sem.get(path)), path
    assert _money(player.get(f'/reservations/{rid}'))  # o dono da reserva continua vendo


def test_telas_so_de_dinheiro(world):
    hidden = _sem_financeiro('admin_sem2', 'admin')
    super_sem = _sem_financeiro('super_sem2', 'superadmin')
    boss, _ = admin_api(username='admin_com2', role='admin')
    for path in ('/admin/owner-payouts', '/admin/owner-payouts/review', '/admin/owner-payouts/review/decisions',
                 '/admin/payment-lab/providers', '/admin/payment-lab/simulations'):
        assert hidden.get(path).status_code == 403, path
        assert boss.get(path).status_code == 200, path
        assert super_sem.get(path).status_code == 200, path
    body = {'provider': 'mercadopago', 'method': 'pix', 'amount_cents': 1000}
    assert hidden.post('/admin/payment-lab/simulations', json=body).status_code == 403
    assert hidden.delete('/admin/payment-lab/simulations').status_code == 403
    assert hidden.post('/admin/owner-payouts/00000000-0000-0000-0000-000000000000/mark-paid', json={}).status_code == 403
    for path in ('/admin/payments', '/admin/reports/summary?date_from=2026-12-01&date_to=2026-12-31',
                 '/admin/refunds', '/admin/streamers', '/admin/cancellation-requests'):
        assert hidden.get(path).status_code == 403, path
        assert super_sem.get(path).status_code == 200, path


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
    hidden = _sem_financeiro('admin_sem5', 'admin')
    super_sem = _sem_financeiro('super_sem5', 'superadmin')
    root, _ = admin_api(username='super_com5', role='superadmin')
    with tx() as conn:
        coupon = one(conn, "select id from coupons where code='A2FIN'")['id']
        conn.execute("update service_incidents set description='Cobrado R$ 9,00', resolved_at=null, started_at=%s", (at(2, 8),))
    patched = hidden.patch(f'/admin/coupons/{coupon}', json={'description': 'Ajuste'})
    assert patched.status_code == 200 and 'discount_value' not in patched.json(), patched.text
    assert super_sem.patch(f'/admin/coupons/{coupon}', json={'description': 'Ajuste super'}).json()['discount_value'] == 500
    assert root.patch(f'/admin/coupons/{coupon}', json={'description': 'Ajuste 2'}).json()['discount_value'] == 500
    assert not _money(hidden.get('/admin/overview'))
    assert _money(super_sem.get('/admin/overview'))
    assert _money(root.get('/admin/overview'))
    sid = '00000000-0000-0000-0000-000000000000'
    decision = {'reason': 'Conferido', 'expected_version': 1, 'idempotency_key': 'a2-decisao-1'}
    for action in ('release', 'reject'):
        assert hidden.post(f'/admin/owner-payouts/review/{sid}/{action}', json=decision).status_code == 403
        assert super_sem.post(f'/admin/owner-payouts/review/{sid}/{action}', json=decision).status_code != 403
        assert root.post(f'/admin/owner-payouts/review/{sid}/{action}', json=decision).status_code != 403
    assert hidden.post(f'/admin/payment-lab/simulations/{sid}/actions', json={'action': 'approve'}).status_code == 403
    assert super_sem.post(f'/admin/payment-lab/simulations/{sid}/actions', json={'action': 'approve'}).status_code != 403
    assert super_sem.post(f'/admin/owner-payouts/{sid}/mark-paid', json={}).status_code != 403
    assert root.post(f'/admin/owner-payouts/{sid}/mark-paid', json={}).status_code != 403


def test_put_parametros_monetarios_exige_financeiro(world):
    with tx() as conn:
        for key, value in (('booking_rate_cents_per_minute', '50'), ('owner_share_bps', '3000')):
            conn.execute("""insert into global_settings(key, value) values (%s, %s::jsonb)
                            on conflict (key) do update set value=excluded.value""", (key, value))
    admin_sem = _sem_financeiro('admin_sem_put', 'admin')
    super_sem = _sem_financeiro('super_sem_put', 'superadmin')
    admin_com, _ = admin_api(username='admin_com_put', role='admin')
    super_com, _ = admin_api(username='super_com_put', role='superadmin')
    operator, _ = admin_api(username='op_put', role='operator')

    for api in (admin_sem, operator):
        assert api.put('/admin/settings/booking_rate_cents_per_minute', json={'value': 99, 'reason': 'teste'}).status_code == 403
        assert api.put('/admin/settings/owner_share_bps', json={'value': 4500, 'reason': 'teste'}).status_code == 403
    with tx() as conn:
        assert one(conn, "select value from global_settings where key='booking_rate_cents_per_minute'")['value'] == 50
        assert one(conn, "select value from global_settings where key='owner_share_bps'")['value'] == 3000

    # Parâmetros não monetários continuam liberados para admin sem Financeiro.
    assert admin_sem.put('/admin/settings/instagram_handle', json={'value': 'timedefora_a2', 'reason': 'teste'}).status_code == 200

    # Admin com Financeiro altera taxa geral (não a parcela crítica); superadmin (mesmo sem Financeiro) altera ambos.
    assert admin_com.put('/admin/settings/booking_rate_cents_per_minute', json={'value': 75, 'reason': 'teste'}).status_code == 200
    assert admin_com.put('/admin/settings/owner_share_bps', json={'value': 3500, 'reason': 'teste'}).status_code == 403
    assert super_sem.put('/admin/settings/booking_rate_cents_per_minute', json={'value': 85, 'reason': 'teste'}).status_code == 200
    assert super_sem.put('/admin/settings/owner_share_bps', json={'value': 3200, 'reason': 'teste'}).status_code == 200
    assert super_com.put('/admin/settings/booking_rate_cents_per_minute', json={'value': 80, 'reason': 'teste'}).status_code == 200
    assert super_com.put('/admin/settings/owner_share_bps', json={'value': 3500, 'reason': 'teste'}).status_code == 200


def test_post_incidente_e_analises_ia_sem_financeiro(world, monkeypatch):
    operator, _ = admin_api(username='op_inc_ia', role='operator')
    admin_sem = _sem_financeiro('admin_sem_ia', 'admin')
    super_sem = _sem_financeiro('super_sem_ia', 'superadmin')
    admin_com, _ = admin_api(username='admin_com_ia', role='admin')
    super_com, _ = admin_api(username='super_com_ia', role='superadmin')

    body = {'console_id': str(world['console']['id']), 'kind': 'other', 'description': 'Cobrança de R$ 19,90 duplicada'}
    for api in (operator, admin_sem):
        created = api.post('/admin/incidents', json=body)
        assert created.status_code == 201, created.text
        assert not _money(created), created.json()
        assert 'R$ •••' in created.json()['description']
    for api in (admin_com, super_sem):
        created_ok = api.post('/admin/incidents', json=body)
        assert created_ok.status_code == 201, created_ok.text
        assert 'owner_approved_cents' in created_ok.json() and 'R$ 19,90' in created_ok.json()['description']
    iid = created_ok.json()['id']

    _liga(super_com, ai_incident_analysis_enabled=True, ai_console_review_enabled=True)
    monkeypatch.setattr(ai_chat, '_call_provider', lambda *a, **kw: 'Valor observado R$ 45,00. Recomendação: pedir ajustes.')

    ai_op = operator.post(f'/admin/incidents/{iid}/ai-analysis')
    assert ai_op.status_code == 200, ai_op.text
    assert not _money(ai_op) and 'R$ •••' in ai_op.json()['content']
    ai_admin_sem = admin_sem.post(f'/admin/incidents/{iid}/ai-analysis')
    assert ai_admin_sem.status_code == 200, ai_admin_sem.text
    assert not _money(ai_admin_sem) and 'R$ •••' in ai_admin_sem.json()['content']
    for api in (operator, admin_sem):
        got = api.get(f'/admin/incidents/{iid}/ai-analysis')
        assert got.status_code == 200, got.text
        assert not _money(got) and 'R$ •••' in got.json()['analysis']['content']
    for api in (admin_com, super_sem):
        got_ok = api.get(f'/admin/incidents/{iid}/ai-analysis')
        assert got_ok.status_code == 200 and 'R$ 45,00' in got_ok.json()['analysis']['content']
    for api in (super_sem, super_com):
        ai_ok = api.post(f'/admin/incidents/{iid}/ai-analysis')
        assert ai_ok.status_code == 200 and 'R$ 45,00' in ai_ok.json()['content']

    owner = make_user('dono_a2_ia', roles=('client', 'owner'))
    cid = world['console']['id']
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s, owner_review_status=%s, owner_pending=%s::jsonb where id=%s',
                     (owner['id'], 'submitted', json.dumps({'rate': {'rate_unit': 'minute', 'rate_cents': 321,
                                                                     'min_minutes': 10, 'max_minutes': 60}}), cid))
    for api in (super_sem, super_com):
        rev = api.post(f'/admin/owner-reviews/{cid}/ai-review')
        assert rev.status_code == 201 and 'R$ 45,00' in rev.json()['content']


def test_pendencias_conta_pagamento_sem_financeiro(world, freeze):
    _pendencias(world, freeze)
    super_sem = _sem_financeiro('super_sem_pend', 'superadmin')
    super_com, _ = admin_api(username='super_com_pend', role='superadmin')
    admin_sem = _sem_financeiro('admin_sem_pend', 'admin')
    admin_com, _ = admin_api(username='admin_com_pend', role='admin')
    operator, _ = admin_api(username='op_pend', role='operator')

    path = '/admin/settings/payment-account/pendencies'
    for api in (super_sem, super_com):
        res = api.get(path)
        assert res.status_code == 200, res.text
        assert _money(res)
        body = res.json()
        assert body['pending_payments'] == 1 and body['open_refunds'] == 1
        assert len(body['items']) == 2 and all(i['reservation_code'] and i['amount_cents'] > 0 for i in body['items'])

    for api in (admin_sem, admin_com, operator):
        assert api.get(path).status_code == 403


def test_popup_alerts_superadmin_com_menu_negado(world, freeze):
    freeze(at(2, 8))
    since = quote(at(2, 7, 55).isoformat())
    with tx() as conn:
        insert(conn, 'service_incidents', {'console_id': world['console']['id'], 'kind': 'other',
                                           'description': 'Incidente popup', 'created_at': at(2, 8)})
    super_sem, super_user = admin_api(username='super_popup_sem', role='superadmin')
    admin_sem, admin_user = admin_api(username='admin_popup_sem', role='admin')
    with tx() as conn:
        for uid in (super_user['id'], admin_user['id']):
            insert(conn, 'user_permissions', {'user_id': uid, 'overrides': Jsonb({'menu:sessoes': False})})
    s_res = super_sem.get(f'/admin/popup-alerts?since={since}')
    a_res = admin_sem.get(f'/admin/popup-alerts?since={since}')
    assert s_res.status_code == 200 and any(i['kind'] == 'incident' for i in s_res.json()['items'])
    assert a_res.status_code == 200 and not any(i['kind'] == 'incident' for i in a_res.json()['items'])
