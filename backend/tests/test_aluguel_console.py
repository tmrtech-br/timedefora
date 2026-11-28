"""Programa de aluguel: interesse, adesão com aceite por cláusula + senha, termos renderizados, simulador e e-mail de venda."""
from app.core.db import tx
from conftest import admin_api, login, make_user


def _deliveries(code: str) -> list[dict]:
    with tx() as conn:
        return conn.execute('select * from notification_deliveries where event_code=%s', (code,)).fetchall()


def test_interesse_avisa_equipe_e_email_do_suporte(world):
    sup, _ = admin_api('chefe_interesse')
    assert sup.put('/admin/settings/support_email', json={'value': 'suporte@teste.com', 'reason': 't'}).status_code == 200
    user = make_user('quer_alugar')
    api = login(user)
    r = api.post('/me/owner-interest', json={'source': 'landing'})
    assert r.status_code == 200 and r.json()['already_registered'] is False
    assert api.post('/me/owner-interest', json={'source': 'landing'}).json()['already_registered'] is True
    to = {d['to_address'] for d in _deliveries('owner_interest')}
    assert 'suporte@teste.com' in to and len(to) >= 2
    assert api.get('/me').json()['owner_interest_at']
    listed = [u for u in sup.get('/admin/users?q=quer_alugar').json() if u['username'] == 'quer_alugar']
    assert listed and listed[0]['owner_interest_at']


def test_cadastro_com_interesse(world):
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    c.get('/health')
    csrf = c.cookies.get('lp_csrf') or ''
    r = c.post('/auth/register', json={'full_name': 'Dono Novo', 'username': 'dono_novo', 'email': 'dono_novo@teste.com',
                                      'password': 'SenhaForte123!x', 'password_confirm': 'SenhaForte123!x', 'accept_terms': True,
                                      'accept_privacy': True, 'owner_interest': True}, headers={'X-CSRF-Token': csrf})
    assert r.status_code in (200, 201), r.text
    with tx() as conn:
        assert conn.execute("select owner_interest_source s from users where username='dono_novo'").fetchone()['s'] == 'signup'


def test_adesao_exige_todas_as_clausulas_e_senha(world):
    user = make_user('aderente')
    api = login(user)
    terms = api.get('/owner/program-terms').json()
    assert terms['is_owner'] is False and len(terms['sections']) >= 8
    assert '{parcela_proprietario}' not in terms['body'] and '30%' in terms['body'] and '70%' in terms['body']
    body = {'policy_version_id': terms['id'], 'accepted_sections': list(range(len(terms['sections']) - 1)), 'password': user['password']}
    assert api.post('/owner/self-enroll', json=body).status_code == 422
    body['accepted_sections'] = list(range(len(terms['sections'])))
    bad = api.post('/owner/self-enroll', json={**body, 'password': 'errada'})
    assert bad.status_code == 422 and bad.json()['code'] == 'invalid_password'
    assert api.post('/owner/self-enroll', json=body).status_code == 200
    assert 'owner' in api.get('/me').json()['roles']
    after = api.get('/owner/program-terms').json()
    assert after['is_owner'] and after['accepted_at']
    assert api.get('/owner/consoles').status_code == 200
    with tx() as conn:
        acc = conn.execute("select details from policy_acceptances where context='owner_enrollment' and user_id=%s", (user['id'],)).fetchone()
        assert acc['details']['password_confirmed'] is True
    staff, _ = admin_api('equipe_nao_adere', role='operator')
    t = staff.get('/owner/program-terms').json()
    r = staff.post('/owner/self-enroll', json={'policy_version_id': t['id'], 'accepted_sections': list(range(len(t['sections']))), 'password': 'SenhaForte123'})
    assert r.status_code == 403


def test_politicas_renderizam_dados_da_empresa(world):
    sup, _ = admin_api('chefe_politica')
    assert sup.put('/admin/settings/company_document', json={'value': '12.345.678/0001-90', 'reason': 't'}).status_code == 200
    from fastapi.testclient import TestClient
    from app.main import app
    body = TestClient(app).get('/policies/terms').json()['body']
    assert '12.345.678/0001-90' in body and '{empresa' not in body
    assert sup.put('/admin/settings/instagram_handle', json={'value': '@nova.conta', 'reason': 't'}).status_code == 200
    assert TestClient(app).get('/features').json()['instagram_handle'] == 'nova.conta'
    assert sup.put('/admin/settings/instagram_handle', json={'value': 'com espaço', 'reason': 't'}).status_code == 422


def test_simulador_de_pagamentos(world):
    sup, _ = admin_api('chefe_lab')
    providers = sup.get('/admin/payment-lab/providers').json()
    assert providers['recommended'] in providers['providers']
    sim = sup.post('/admin/payment-lab/simulations', json={'provider': 'mercadopago', 'method': 'pix', 'amount_cents': 10000}).json()
    sid = sim['id']
    act = lambda a, **kw: sup.post(f'/admin/payment-lab/simulations/{sid}/actions', json={'action': a, **kw})
    assert act('payout').status_code == 409
    led = act('approve').json()['ledger']
    assert led['gross_cents'] == 10000 and led['gateway_fee_cents'] == 99 and led['owner_due_cents'] == 3000
    assert act('payout').json()['ledger']['owner_paid_cents'] == 3000
    led = act('refund', amount_cents=5000).json()['ledger']
    assert led['owner_pending_cents'] == -1500   # repasse pago acima do devido: compensação futura
    assert act('refund', amount_cents=999999).status_code == 422
    led = act('transfer').json()['ledger']
    assert led['company_pending_cents'] == 0 and led['company_transferred_cents'] > 0
    assert len(sup.get('/admin/payment-lab/simulations').json()[0]['events']) == 5
    op, _ = admin_api('operador_lab', role='operator')
    assert op.get('/admin/payment-lab/simulations').status_code == 403


def test_agentes_listam_liberacao_para_proprietarios(world):
    sup, _ = admin_api('chefe_agente')
    aid = str(world['agent']['id'])
    assert sup.patch(f'/admin/agents/{aid}', json={'available_to_owners': True}).status_code == 200
    row = next(a for a in sup.get('/admin/agents').json() if a['id'] == aid)
    assert row['available_to_owners'] is True


def test_jogo_em_breve_aparece_mas_nao_vende(world, freeze):
    from conftest import at, reserve
    sup, _ = admin_api('chefe_breve')
    gid = str(world['game']['id'])
    assert sup.patch(f'/admin/games/{gid}', json={'is_coming_soon': True}).status_code == 200
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    slug = world['game']['slug']
    detail = c.get(f'/catalog/games/{slug}').json()
    assert detail['coming_soon'] is True and detail['status'] == 'coming_soon' and detail['status_label'] == 'Em breve'
    freeze(at(2, 8, 0))
    r = reserve(login(make_user('quer_jogar_breve')), world, 10)
    assert r.status_code == 409 and r.json()['code'] == 'coming_soon'


def test_superadmin_ve_portal_de_dono_sem_aceite_vigente(world):
    sup, _ = admin_api('chefe_vista')
    owner = make_user('dono_sem_aceite', roles=('client', 'owner'))
    assert login(owner).get('/owner/consoles').status_code == 403
    assert sup.get('/owner/consoles', headers={'X-View-Owner': str(owner['id'])}).status_code == 200
