"""Programa de aluguel: interesse, adesão com aceite por cláusula + senha, termos renderizados, simulador e e-mail de venda."""
from app.core.db import tx
from conftest import admin_api, login, make_user

import pytest
from datetime import timedelta
from psycopg.types.json import Jsonb
from conftest import at, enrollment_payload, reserve, pay
from app.services import owner_terms, scheduling


@pytest.fixture
def v21():
    """Agenda isolada de QA; nunca acessa o banco da aplicação em execução."""
    start = at(2, 8)
    with tx() as conn:
        conn.execute("update policy_documents set requires_legal_review=false where kind='owner_terms' and version='2.1'")
        for key, value in {'owner_terms_v21_enabled': True, 'owner_terms_v21_starts_at': start.isoformat(),
                           'owner_terms_v21_notice_at': (start - timedelta(days=30)).isoformat()}.items():
            conn.execute('insert into global_settings(key,value) values (%s,%s) on conflict(key) do update set value=excluded.value',
                         (key, Jsonb(value)))
    yield start
    with tx() as conn:
        conn.execute("update policy_documents set requires_legal_review=true where kind='owner_terms' and version='2.1'")


def _sellable_owner(world):
    owner = make_user('dono_v21', roles=('client', 'owner'), accept_terms=False)
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'], world['console']['id']))
        conn.execute("insert into owner_console_rates(console_id,min_minutes,max_minutes,rate_unit,rate_cents) values (%s,10,60,'minute',100)",
                     (world['console']['id'],))
    return owner, login(owner)


def test_v21_antigo_recusa_bloqueia_novas_vendas_preserva_pagamento(world, freeze, v21):
    freeze(v21 - timedelta(minutes=1))
    owner, api = _sellable_owner(world)
    old = api.get('/owner/program-terms').json()
    assert old['notice']['version'] == '2.1' and not old['notice']['active']
    assert api.post('/owner/self-enroll', json=enrollment_payload(old)).status_code == 200
    with tx() as conn:
        previous = conn.execute('select * from policy_acceptances where user_id=%s', (owner['id'],)).fetchall()
    player = login(make_user('jogador_v21'))
    started = reserve(player, world, 10)
    assert started.status_code == 201, started.text
    freeze(v21)
    terms = api.get('/owner/program-terms').json()
    assert terms['version'] == '2.1' and terms['accepted_at'] is None
    refused = api.post('/owner/enrollment', json={**enrollment_payload(terms), 'accepted': False})
    assert refused.status_code == 422
    assert reserve(login(make_user('outro_v21')), world, 10).status_code == 409
    with tx() as conn:
        assert scheduling.eligible_consoles(conn, world['game']['id']) == []
        assert conn.execute('select * from policy_acceptances where user_id=%s', (owner['id'],)).fetchall() == previous
    assert api.get('/owner/consoles').status_code == 200
    assert api.get('/owner/settlements').status_code == 200
    cid = world['console']['id']
    assert api.patch(f'/owner/consoles/{cid}/availability', json={'paused': True}).status_code == 200
    assert api.patch(f'/owner/consoles/{cid}/availability', json={'paused': False}).status_code == 403
    assert pay(player, started.json()['id']).status_code == 200
    assert api.post('/owner/self-enroll', json=enrollment_payload(terms)).status_code == 200
    assert api.patch(f'/owner/consoles/{cid}/availability', json={'paused': False}).status_code == 200
    with tx() as conn:
        assert len(scheduling.eligible_consoles(conn, world['game']['id'])) == 1
        rows = conn.execute('select * from policy_acceptances where user_id=%s order by accepted_at', (owner['id'],)).fetchall()
        assert len(rows) == 2 and rows[0] == previous[0]
        assert rows[1]['details']['body'] == terms['body']
        assert rows[1]['details']['version'] == '2.1'


def test_v21_novo_clausulas_senha_snapshot_e_idempotencia(world, freeze, v21):
    freeze(v21)
    user = make_user('novo_v21')
    api = login(user)
    terms = api.get('/owner/program-terms').json()
    body = enrollment_payload(terms)
    assert api.post('/owner/self-enroll', json={**body, 'accepted_sections': []}).status_code == 422
    assert api.post('/owner/self-enroll', json={**body, 'password': 'errada'}).status_code == 422
    assert api.post('/owner/self-enroll', json={**body, 'text_hash': '0' * 64}).status_code == 409
    assert api.post('/owner/self-enroll', json=body).status_code == 200
    assert api.post('/owner/self-enroll', json=body).status_code == 200
    assert 'owner' in api.get('/me').json()['roles']
    with tx() as conn:
        rows = conn.execute("select details from policy_acceptances where user_id=%s and context='owner_enrollment'", (user['id'],)).fetchall()
        assert len(rows) == 1 and rows[0]['details']['body'] == terms['body']
        conn.execute("insert into global_settings(key,value) values ('owner_share_bps','4000')")
    assert api.post('/owner/self-enroll', json=body).status_code == 409
    with tx() as conn:
        assert conn.execute("select details from policy_acceptances where user_id=%s and context='owner_enrollment'", (user['id'],)).fetchone() == rows[0]


def test_v21_flag_desligada_nao_filtra_consoles_nem_mostra_minuta(world, freeze, v21):
    freeze(v21)
    _, api = _sellable_owner(world)
    with tx() as conn:
        conn.execute("update global_settings set value='false' where key='owner_terms_v21_enabled'")
        assert len(scheduling.eligible_consoles(conn, world['game']['id'])) == 1
    t = api.get('/owner/program-terms').json()
    assert t['version'] != '2.1' and t['notice'] is None
    assert reserve(login(make_user('flag_off_v21')), world, 10).status_code == 201


def test_v21_console_da_plataforma_nao_exige_aceite(world, freeze, v21):
    freeze(v21)
    with tx() as conn:
        assert len(scheduling.eligible_consoles(conn, world['game']['id'])) == 1
    assert reserve(login(make_user('plataforma_v21')), world, 10).status_code == 201


def test_v21_ativacao_durante_espera_do_console_nao_cria_reserva(world, freeze, v21, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    freeze(v21 - timedelta(seconds=1))
    _sellable_owner(world)
    player = login(make_user('corrida_v21'))
    waiting, resume = Event(), Event()
    original = scheduling.lock_consoles_for_capacity

    def blocked(conn, ids):
        waiting.set()
        assert resume.wait(10)
        return original(conn, ids)

    monkeypatch.setattr(scheduling, 'lock_consoles_for_capacity', blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(reserve, player, world, 10)
        try:
            assert waiting.wait(10)
            freeze(v21)
        finally:
            resume.set()
        assert future.result(timeout=10).status_code == 409
    with tx() as conn:
        assert conn.execute('select count(*) n from reservations').fetchone()['n'] == 0


def test_v21_lock_serializa_publicacao_com_aceite_e_venda(world):
    with tx() as reader:
        owner_terms.lock(reader)
        with tx() as writer:
            assert not writer.execute('select pg_try_advisory_xact_lock(%s) ok', (owner_terms.LOCK_ID,)).fetchone()['ok']
    with tx() as writer:
        assert writer.execute('select pg_try_advisory_xact_lock(%s) ok', (owner_terms.LOCK_ID,)).fetchone()['ok']


def test_v21_aceites_concorrentes_nao_duplicam(world, freeze, v21):
    from concurrent.futures import ThreadPoolExecutor
    freeze(v21)
    user = make_user('aceite_corrida_v21')
    apis = [login(user), login(user)]
    body = enrollment_payload(apis[0].get('/owner/program-terms').json())
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda api: api.post('/owner/self-enroll', json=body).status_code, apis))
    assert results == [200, 200]
    with tx() as conn:
        assert conn.execute("select count(*) n from policy_acceptances where user_id=%s and context='owner_enrollment'", (user['id'],)).fetchone()['n'] == 1
        assert conn.execute("select count(*) n from audit_logs where action='owner.terms_accepted' and actor_user_id=%s", (user['id'],)).fetchone()['n'] == 1


def test_v21_ativacao_entre_validacao_python_e_insert_sql(world, freeze, v21, monkeypatch):
    freeze(v21 - timedelta(seconds=1))
    _sellable_owner(world)
    player = login(make_user('corrida_insert_v21'))
    original = scheduling.insert

    def crossed(conn, table, data, *args, **kwargs):
        if table == 'reservations':
            freeze(v21)
        return original(conn, table, data, *args, **kwargs)

    monkeypatch.setattr(scheduling, 'insert', crossed)
    result = reserve(player, world, 10)
    assert result.status_code == 409 and result.json()['code'] == 'owner_terms_required'
    with tx() as conn:
        assert conn.execute('select count(*) n from reservations').fetchone()['n'] == 0


def test_v21_aceite_antigo_na_fronteira_sql_desfaz_concessao_de_papel(world, freeze, v21, monkeypatch):
    from app.services import owners
    freeze(v21 - timedelta(seconds=1))
    user = make_user('aceite_insert_v21', accept_terms=False)
    api = login(user)
    body = enrollment_payload(api.get('/owner/program-terms').json())
    original = owners.one

    def crossed(conn, query, params=None):
        if query.startswith('insert into policy_acceptances'):
            freeze(v21)
        return original(conn, query, params)

    monkeypatch.setattr(owners, 'one', crossed)
    result = api.post('/owner/self-enroll', json=body)
    assert result.status_code == 409 and result.json()['code'] == 'outdated_terms'
    assert 'owner' not in api.get('/me').json()['roles']
    with tx() as conn:
        assert conn.execute('select count(*) n from policy_acceptances where user_id=%s', (user['id'],)).fetchone()['n'] == 0


def test_v21_agendamento_exige_revisao_30_dias_e_nao_publica_minuta(world, freeze):
    from fastapi.testclient import TestClient
    from app.main import app
    freeze(at(2, 8))
    admin, _ = admin_api('agenda_v21')
    starts = at(2, 8) + timedelta(days=31)
    setting = lambda key, value: admin.put(f'/admin/settings/{key}', json={'value': value, 'reason': 'QA MEL-0039'})
    assert setting('owner_terms_v21_starts_at', '2027-01-02').status_code == 422
    assert setting('owner_terms_v21_starts_at', starts.isoformat()).status_code == 200
    assert setting('owner_terms_v21_enabled', True).json()['code'] == 'owner_terms_review_required'
    with tx() as conn:
        conn.execute("update policy_documents set requires_legal_review=false where kind='owner_terms' and version='2.1'")
    try:
        assert setting('owner_terms_v21_enabled', True).status_code == 200
        assert setting('owner_terms_v21_starts_at', (at(2, 8) + timedelta(days=29)).isoformat()).status_code == 422
        assert setting('owner_terms_v21_notice_at', at(2, 8).isoformat()).status_code == 422
        public = TestClient(app).get('/policies/owner_terms').json()
        assert public['version'] != '2.1'
        assert admin.post('/admin/policies', json={'kind': 'owner_terms', 'version': '2.1', 'title': 'QA', 'body': 'Texto candidato para QA apenas.'}).status_code == 409
    finally:
        with tx() as conn:
            conn.execute("update policy_documents set requires_legal_review=true where kind='owner_terms' and version='2.1'")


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
                                      'accept_privacy': True, 'confirm_adult': True, 'owner_interest': True}, headers={'X-CSRF-Token': csrf})
    assert r.status_code in (200, 201), r.text
    with tx() as conn:
        assert conn.execute("select owner_interest_source s from users where username='dono_novo'").fetchone()['s'] == 'signup'


def test_adesao_exige_todas_as_clausulas_e_senha(world):
    user = make_user('aderente')
    api = login(user)
    terms = api.get('/owner/program-terms').json()
    assert terms['is_owner'] is False and len(terms['sections']) >= 8
    assert terms['previously_accepted'] is False
    assert '{parcela_proprietario}' not in terms['body'] and '30%' in terms['body'] and '70%' in terms['body']
    body = {'policy_version_id': terms['id'], 'text_hash': terms['text_hash'],
            'accepted_sections': list(range(len(terms['sections']) - 1)), 'password': user['password']}
    assert api.post('/owner/self-enroll', json=body).status_code == 422
    body['accepted_sections'] = list(range(len(terms['sections'])))
    bad = api.post('/owner/self-enroll', json={**body, 'password': 'errada'})
    assert bad.status_code == 422 and bad.json()['code'] == 'invalid_password'
    assert api.post('/owner/self-enroll', json=body).status_code == 200
    assert 'owner' in api.get('/me').json()['roles']
    after = api.get('/owner/program-terms').json()
    assert after['is_owner'] and after['accepted_at'] and after['previously_accepted']
    assert api.get('/owner/consoles').status_code == 200
    with tx() as conn:
        acc = conn.execute("select details from policy_acceptances where context='owner_enrollment' and user_id=%s", (user['id'],)).fetchone()
        assert acc['details']['password_confirmed'] is True
    staff, _ = admin_api('equipe_nao_adere', role='operator')
    t = staff.get('/owner/program-terms').json()
    r = staff.post('/owner/self-enroll', json={'policy_version_id': t['id'], 'text_hash': t['text_hash'],
                                           'accepted_sections': list(range(len(t['sections']))), 'password': 'SenhaForte123'})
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
