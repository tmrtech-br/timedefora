"""Card 583: resposta generica ao cliente (invalid_coupon/own_console) e diagnostico sem PII para equipe autorizada."""
import pytest
from psycopg.types.json import Jsonb

from app.core.db import all_, insert, one, tx
from conftest import TestClient, admin_api, at, login, make_user, reserve
from test_card499_streamers import _coupon, _setup, _streamer
from test_card499_streamers_tela import _checkout, _console_of, _patch, _platform_console


FORBIDDEN_CLIENT_TERMS = (
    'streamer',
    'proprietário',
    'proprietario',
    'conta vinculada',
    'e-mail',
    'email',
    'pix',
    'dono_st',
    'dono@exemplo.com',
    'dono_st@teste.com',
    'fulana',
)


def _setup_own_match(world, freeze, match: str):
    """Prepara console de proprietario (dono_st@teste.com, Pix dono@exemplo.com) e streamer com a coincidencia pedida."""
    admin, streamer = _setup(world, freeze, owned=True)
    with tx() as conn:
        owner = one(conn, "select id from users where username='dono_st'")
        coupon = one(conn, "select id, code from coupons where streamer_id=%s", (streamer['id'],))
    patches = {
        'linked_account': {'owner_user_id': str(owner['id'])},
        'email': {'email': 'DONO_ST@teste.com'},
        'pix_key': {'pix_key_type': 'email', 'pix_key': 'dono@exemplo.com'},
        'cross_email_pix': {'email': 'dono@exemplo.com'},
        'cross_pix_email': {'pix_key_type': 'email', 'pix_key': 'dono_st@teste.com'},
    }
    updated = _patch(admin, streamer, **patches[match])
    return admin, updated, coupon, owner


@pytest.mark.parametrize('match', ['linked_account', 'email', 'pix_key', 'cross_email_pix', 'cross_pix_email'])
def test_cliente_recebe_mensagem_generica_e_subcodigo_sem_vazar_motivo_ou_pii(world, freeze, match):
    _setup_own_match(world, freeze, match)
    r = _checkout(world, freeze)
    assert r.status_code == 422, r.text
    body = r.json()
    assert body['code'] == 'invalid_coupon', body
    assert body['subcode'] == 'own_console', body
    assert set(body.keys()) == {'detail', 'code', 'subcode'}, body
    raw = r.text.lower()
    for term in FORBIDDEN_CLIENT_TERMS:
        assert term not in raw, (match, term, body)
    with tx() as conn:
        assert not all_(conn, 'select 1 from coupon_redemptions')


def test_checkout_mesmo_chamado_por_admin_retorna_mensagem_generica(world, freeze):
    admin, _, _, _ = _setup_own_match(world, freeze, 'pix_key')
    freeze(at(2, 8, 0))
    r = reserve(admin, world, 10, coupon_code='FULANA10')
    assert r.status_code == 422, r.text
    body = r.json()
    assert body['code'] == 'invalid_coupon' and body['subcode'] == 'own_console', body
    raw = r.text.lower()
    for term in FORBIDDEN_CLIENT_TERMS:
        assert term not in raw, (term, body)


def test_antifraude_preservada_com_console_alternativo_e_sem_cupom(world, freeze):
    admin, streamer, _, owner = _setup_own_match(world, freeze, 'linked_account')
    with tx() as conn:
        own = one(conn, 'select * from consoles where id=%s', (world['console']['id'],))
    # Sem outro console, recusa com cupom e aceita sem cupom.
    r = _checkout(world, freeze)
    assert (r.status_code, r.json()['code'], r.json()['subcode']) == (422, 'invalid_coupon', 'own_console')
    assert reserve(login(make_user('sem_cupom_583')), world, 10).status_code == 201
    # Com outro console disponivel, pula o do proprio streamer e conclui no outro console.
    other = _platform_console(world, own['code'] + 'Z')
    r2 = reserve(login(make_user('cliente_583_ok')), world, 10, coupon_code='FULANA10')
    assert r2.status_code == 201 and _console_of(r2) == other, r2.text

    # B7: no console de OUTRA pessoa (dono diferente do streamer), o cupom de parceria e aceito no checkout.
    outro_dono = make_user('outro_dono_583', roles=('client', 'owner'))
    _patch(admin, streamer, owner_user_id=str(outro_dono['id']), email='canal-outro@exemplo.com')
    r3 = reserve(login(make_user('cliente_583_outro_dono')), world, 10, coupon_code='FULANA10',
                 console_id=str(own['id']))
    assert r3.status_code == 201, r3.text
    assert _console_of(r3) == str(own['id'])
    assert r3.json()['discount_cents'] > 0
    with tx() as conn:
        assert one(conn, 'select 1 from coupon_redemptions where reservation_id=%s', (r3.json()['id'],))
    assert owner['id'] != outro_dono['id']


@pytest.mark.parametrize(('match', 'expected_reason', 'expected_label'), [
    ('linked_account', 'linked_account', 'Conta de proprietário vinculada'),
    ('email', 'email', 'E-mail em comum'),
    ('pix_key', 'pix_key', 'Chave Pix em comum'),
    ('cross_email_pix', 'pix_key', 'Chave Pix em comum'),
    ('cross_pix_email', 'pix_key', 'Chave Pix em comum'),
])
def test_admin_e_operador_autorizados_veem_motivo_especifico_sem_expor_pii(world, freeze, match, expected_reason, expected_label):
    admin, streamer, coupon, _ = _setup_own_match(world, freeze, match)
    operator, _ = admin_api('operador_583', role='operator')
    admin_sem_fin, admin_sem_user = admin_api('admin_sem_fin_583', role='admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': admin_sem_user['id'], 'overrides': Jsonb({'menu:financeiro': False})})

    cid = str(world['console']['id'])
    url = f"/admin/coupons/{coupon['id']}/console-check?console_id={cid}"

    # M1(B): sem Financeiro (operador ou admin sem menu:financeiro), recebe apenas blocked e subcode (sem reasons/reason_labels).
    for staff_no_fin in (operator, admin_sem_fin):
        res = staff_no_fin.get(url)
        assert res.status_code == 200, res.text
        data = res.json()
        assert data['blocked'] is True
        assert data['subcode'] == 'own_console'
        assert 'reasons' not in data and 'reason_labels' not in data, data
        raw = res.text.lower()
        for secret in ('dono_st', 'dono@exemplo.com', 'dono_st@teste.com', 'streamer@exemplo.com', 'r$',
                       'conta de proprietário', 'e-mail em comum', 'chave pix em comum'):
            assert secret not in raw, (secret, data)

    # Com Financeiro (admin com Financeiro / superadmin), recebe o motivo especifico sem PII.
    res = admin.get(url)
    assert res.status_code == 200, res.text
    data = res.json()
    assert data['blocked'] is True
    assert data['subcode'] == 'own_console'
    assert data['reasons'] == [expected_reason]
    assert data['reason_labels'] == [expected_label]
    assert expected_label in data['detail']
    raw = res.text.lower()
    for secret in ('dono_st', 'dono@exemplo.com', 'dono_st@teste.com', 'streamer@exemplo.com', 'r$'):
        assert secret not in raw, (secret, data)

    # Admin autorizado tambem pode testar diretamente pelo streamer.
    sres = admin.get(f"/admin/streamers/{streamer['id']}/console-check?console_id={cid}")
    assert sres.status_code == 200, sres.text
    sdata = sres.json()
    assert sdata['blocked'] is True and sdata['subcode'] == 'own_console'
    assert sdata['reasons'] == [expected_reason] and sdata['reason_labels'] == [expected_label]
    for secret in ('dono_st', 'dono@exemplo.com', 'dono_st@teste.com', 'streamer@exemplo.com'):
        assert secret not in sres.text.lower(), (secret, sdata)


def test_diagnostico_permite_console_sem_coincidencia_e_cupom_comum(world, freeze):
    admin, streamer, coupon, _ = _setup_own_match(world, freeze, 'email')
    other_console = _platform_console(world, 'PLAT-583')
    res = admin.get(f"/admin/coupons/{coupon['id']}/console-check?console_id={other_console}")
    assert res.status_code == 200, res.text
    data = res.json()
    assert data['blocked'] is False and data['subcode'] is None and data['reasons'] == [] and data['reason_labels'] == []
    assert 'Sem bloqueio por coincidência de proprietário' in data['detail']
    assert 'permitido' not in data['detail'].lower()
    # Cupom comum (sem streamer) tambem retorna sem bloqueio por coincidencia.
    plain = admin.post('/admin/coupons', json={'code': 'GERAL583', 'discount_type': 'percent', 'discount_value': 5}).json()
    res2 = admin.get(f"/admin/coupons/{plain['id']}/console-check?console_id={world['console']['id']}")
    assert res2.status_code == 200 and res2.json()['blocked'] is False and res2.json()['is_partnership'] is False
    assert 'Sem bloqueio por coincidência de proprietário' in res2.json()['detail']


def test_cadastro_e_detalhe_do_streamer_avisam_coincidencia_sem_identificar_proprietario(world, freeze):
    admin, streamer, _, _ = _setup_own_match(world, freeze, 'email')
    assert streamer['owner_match_reasons'] == ['email']
    assert streamer['owner_match_labels'] == ['E-mail em comum']
    # Resposta do PATCH nao revela quem e o proprietario nem a chave Pix do proprietario.
    assert 'dono_st' not in str(streamer).replace('dono_st@teste.com', '')
    assert 'dono@exemplo.com' not in str(streamer)

    # Detalhe tambem traz o motivo especifico da coincidencia, sem o e-mail/Pix do proprietario.
    detail_res = admin.get(f"/admin/streamers/{streamer['id']}")
    assert detail_res.status_code == 200, detail_res.text
    detail = detail_res.json()
    assert detail['owner_match_reasons'] == ['email']
    assert detail['owner_match_labels'] == ['E-mail em comum']
    assert 'dono@exemplo.com' not in detail_res.text.lower()

    # Novo streamer criado ja com Pix coincidente recebe o aviso na criacao sem expor qual dono nem a chave.
    created_res = admin.post('/admin/streamers', json={
        'name': 'Streamer Coincidente',
        'platforms': ['youtube'],
        'commission_bps': 1000,
        'pix_key_type': 'email',
        'pix_key': 'dono@exemplo.com',
    })
    assert created_res.status_code == 201, created_res.text
    created = created_res.json()
    assert created['owner_match_reasons'] == ['pix_key']
    assert created['owner_match_labels'] == ['Chave Pix em comum']
    assert 'dono_st' not in created_res.text.lower()
    assert 'dono@exemplo.com' not in created_res.text.lower()


def test_nao_autorizados_nao_veem_motivo_especifico(world, freeze):
    admin, streamer, coupon, owner = _setup_own_match(world, freeze, 'pix_key')
    cid = str(world['console']['id'])
    coupon_url = f"/admin/coupons/{coupon['id']}/console-check?console_id={cid}"
    streamer_url = f"/admin/streamers/{streamer['id']}/console-check?console_id={cid}"

    # Visitante nao autenticado -> 401
    from app.main import app
    anon = TestClient(app)
    assert anon.get(coupon_url).status_code == 401
    assert anon.get(streamer_url).status_code == 401

    # Cliente comum -> 403
    client = login(make_user('cliente_nao_aut'))
    assert client.get(coupon_url).status_code == 403
    assert client.get(streamer_url).status_code == 403

    # Proprietario do console -> 403 nos endpoints admin, e mensagem generica no checkout
    with tx() as conn:
        owner_row = one(conn, 'select * from users where id=%s', (owner['id'],))
    owner_api = login({'id': str(owner_row['id']), 'username': owner_row['username'],
                       'email': owner_row['email'], 'password': 'SenhaForte123'})
    assert owner_api.get(coupon_url).status_code == 403
    assert owner_api.get(streamer_url).status_code == 403
    freeze(at(2, 8, 0))
    owner_checkout = reserve(owner_api, world, 10, coupon_code='FULANA10')
    assert (owner_checkout.status_code, owner_checkout.json()['code'], owner_checkout.json()['subcode']) == (
        422, 'invalid_coupon', 'own_console'
    )
    for term in FORBIDDEN_CLIENT_TERMS:
        assert term not in owner_checkout.text.lower(), (term, owner_checkout.text)

    # IDs inexistentes -> 404
    missing = '00000000-0000-0000-0000-000000000001'
    assert admin.get(f"/admin/coupons/{missing}/console-check?console_id={cid}").status_code == 404
    assert admin.get(f"/admin/coupons/{coupon['id']}/console-check?console_id={missing}").status_code == 404
    assert admin.get(f"/admin/streamers/{missing}/console-check?console_id={cid}").status_code == 404
    assert admin.get(f"/admin/streamers/{streamer['id']}/console-check?console_id={missing}").status_code == 404

    # Operador sem permissao de precos -> 403 no check de cupom; operador nunca acessa /admin/streamers
    op_sem_precos, op_user = admin_api('op_sem_precos_583', role='operator')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': op_user['id'], 'overrides': Jsonb({'menu:precos': False})})
    assert op_sem_precos.get(coupon_url).status_code == 403
    assert op_sem_precos.get(streamer_url).status_code == 403

    # Operador com precos acessa coupon-check (sem reasons), mas nao acessa /admin/streamers/...
    op_ok, _ = admin_api('op_ok_583', role='operator')
    op_res = op_ok.get(coupon_url)
    assert op_res.status_code == 200 and 'reasons' not in op_res.json() and 'reason_labels' not in op_res.json()
    assert op_ok.get(streamer_url).status_code == 403

    # Admin sem Financeiro nao acessa /admin/streamers/... e no coupon-check nao ve reasons
    admin_sem_fin, admin_user = admin_api('admin_sem_fin_auth_583', role='admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': admin_user['id'], 'overrides': Jsonb({'menu:financeiro': False})})
    assert admin_sem_fin.get(streamer_url).status_code == 403
    adm_res = admin_sem_fin.get(coupon_url)
    assert adm_res.status_code == 200 and 'reasons' not in adm_res.json() and 'reason_labels' not in adm_res.json()


def test_m1_auditoria_e_rate_limit_em_console_check_e_streamer_write(world, freeze):
    admin, streamer, coupon, _ = _setup_own_match(world, freeze, 'pix_key')
    operator, op_user = admin_api('op_audit_583', role='operator')
    cid = str(world['console']['id'])
    coupon_url = f"/admin/coupons/{coupon['id']}/console-check?console_id={cid}"
    streamer_url = f"/admin/streamers/{streamer['id']}/console-check?console_id={cid}"

    # 1) console-check grava auditoria com ator, rota, console_id e cupom/streamer, sem PII e sem reasons (MEDIA M2).
    assert operator.get(coupon_url).status_code == 200
    assert admin.get(coupon_url).status_code == 200
    assert admin.get(streamer_url).status_code == 200
    with tx() as conn:
        c_logs = all_(conn, "select actor_user_id, table_name, record_id, details from audit_logs where action='coupon.console_checked' order by id asc")
        s_log = one(conn, "select actor_user_id, table_name, record_id, details from audit_logs where action='streamer.console_checked' order by id desc limit 1")
        st_logs = all_(conn, "select action, details from audit_logs where action in ('streamer.created','streamer.updated') order by id desc")
    assert len(c_logs) == 2
    op_log, adm_c_log = c_logs
    assert str(op_log['actor_user_id']) == str(op_user['id'])
    assert str(op_log['record_id']) == str(coupon['id'])
    assert op_log['details']['route'] == '/admin/coupons/{cid}/console-check'
    assert op_log['details']['console_id'] == cid
    assert op_log['details']['coupon_id'] == str(coupon['id'])
    assert op_log['details']['blocked'] is True and op_log['details']['reasons_exposed'] is False
    assert adm_c_log['details']['blocked'] is True and adm_c_log['details']['reasons_exposed'] is True
    assert 'reasons' not in op_log['details'] and 'reasons' not in adm_c_log['details']

    assert s_log is not None
    assert s_log['actor_user_id'] is not None
    assert str(s_log['record_id']) == str(streamer['id'])
    assert s_log['details']['route'] == '/admin/streamers/{sid}/console-check'
    assert s_log['details']['console_id'] == cid
    assert s_log['details']['streamer_id'] == str(streamer['id'])
    assert s_log['details']['blocked'] is True and s_log['details']['reasons_exposed'] is True
    assert 'reasons' not in s_log['details']

    # POST/PATCH de streamer grava apenas owner_match_checked (sem owner_match_reasons e sem valor de e-mail/Pix).
    assert st_logs and all(row['details'].get('owner_match_checked') is True for row in st_logs), st_logs
    assert all('owner_match_reasons' not in row['details'] and 'reasons' not in row['details'] for row in st_logs), st_logs

    # Admin com Auditoria e SEM Financeiro consulta GET /admin/audit e nao ve motivos nem PII.
    adm_audit, u_audit = admin_api('adm_so_audit_583', role='admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': u_audit['id'], 'overrides': Jsonb({'menu:financeiro': False})})
    audit_res = adm_audit.get('/admin/audit?limit=100')
    assert audit_res.status_code == 200, audit_res.text
    card583_rows = [
        row for row in audit_res.json()
        if row['action'] in ('coupon.console_checked', 'streamer.console_checked', 'streamer.created', 'streamer.updated')
    ]
    assert {row['action'] for row in card583_rows} >= {'coupon.console_checked', 'streamer.console_checked', 'streamer.created'}
    for row in card583_rows:
        det = row.get('details') or {}
        assert 'reasons' not in det and 'owner_match_reasons' not in det, row
        for secret in ('dono_st', 'dono@exemplo.com', 'dono_st@teste.com', 'streamer@exemplo.com'):
            assert secret not in str(det).lower(), (secret, row)
        non_field_det = {k: v for k, v in det.items() if k != 'fields'}
        for reason_code in ('pix_key', 'linked_account'):
            assert reason_code not in str(non_field_det).lower(), (reason_code, row)

    # 2) Rate limit em console-check dispara HTTP 429 (compartilhado por usuario nos dois endpoints).
    op_rl, _ = admin_api('op_rl_583', role='operator')
    statuses = [op_rl.get(coupon_url).status_code for _ in range(16)]
    assert statuses[-1] == 429 and all(s == 200 for s in statuses[:-1]), statuses

    adm_rl, _ = admin_api('adm_rl_583', role='admin')
    s_statuses = [adm_rl.get(streamer_url).status_code for _ in range(16)]
    assert s_statuses[-1] == 429 and all(s == 200 for s in s_statuses[:-1]), s_statuses

    # 3) Rate limit em POST/PATCH /admin/streamers evita sondagem repetida via owner_match.
    adm_probe, _ = admin_api('adm_probe_583', role='admin')
    probe_statuses = [adm_probe.patch(f"/admin/streamers/{streamer['id']}", json={'contact': f'c{i}'}).status_code for i in range(16)]
    assert probe_statuses[-1] == 429 and all(s == 200 for s in probe_statuses[:-1]), probe_statuses


def test_b1_pix_corrompido_de_outro_proprietario_nao_derruba_streamers(world, freeze):
    admin, streamer, _, _ = _setup_own_match(world, freeze, 'email')
    broken_owner = make_user('dono_corrompido_583', roles=('client', 'owner'))
    with tx() as conn:
        insert(conn, 'consoles', {
            'code': 'BRK-583', 'name': 'Console Corrompido', 'platform_id': world['platform']['id'],
            'status': 'online', 'owner_user_id': broken_owner['id'],
        })
        conn.execute(
            """insert into owner_payout_destinations(user_id, kind, destination_enc, masked)
               values (%s, 'pix', %s, '••••00')""",
            (broken_owner['id'], 'TOKEN_PIX_CORROMPIDO_NAO_BASE64!!!'),
        )
    # POST, PATCH e GET detalhe continuam 200/201 (nao 500) e mantem deteccao valida.
    r_detail = admin.get(f"/admin/streamers/{streamer['id']}")
    assert r_detail.status_code == 200 and r_detail.json()['owner_match_reasons'] == ['email'], r_detail.text
    r_patch = admin.patch(f"/admin/streamers/{streamer['id']}", json={'notes': 'verificacao b1'})
    assert r_patch.status_code == 200 and r_patch.json()['owner_match_reasons'] == ['email'], r_patch.text
    r_post = admin.post('/admin/streamers', json={
        'name': 'Streamer B1 OK',
        'platforms': ['twitch'],
        'commission_bps': 1000,
        'pix_key_type': 'email',
        'pix_key': 'dono@exemplo.com',
    })
    assert r_post.status_code == 201 and r_post.json()['owner_match_reasons'] == ['pix_key'], r_post.text


def test_m2b_owner_match_exige_financeiro_e_usuarios_ou_repasses(world, freeze):
    _, streamer, coupon, _ = _setup_own_match(world, freeze, 'pix_key')
    cid = str(world['console']['id'])
    # Admin com Financeiro mas SEM usuarios e SEM repasses nao recebe owner_match_* nem reasons no console-check.
    adm_restrito, u_restrito = admin_api('adm_so_fin_583', role='admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {
            'user_id': u_restrito['id'],
            'overrides': Jsonb({'menu:usuarios': False, 'menu:repasses': False}),
        })
    r_det = adm_restrito.get(f"/admin/streamers/{streamer['id']}")
    assert r_det.status_code == 200 and 'owner_match_reasons' not in r_det.json() and 'owner_match_labels' not in r_det.json()
    r_pat = adm_restrito.patch(f"/admin/streamers/{streamer['id']}", json={'notes': 'sem aviso'})
    assert r_pat.status_code == 200 and 'owner_match_reasons' not in r_pat.json() and 'owner_match_labels' not in r_pat.json()
    r_pos = adm_restrito.post('/admin/streamers', json={
        'name': 'Streamer Restrito M2B',
        'platforms': ['twitch'],
        'commission_bps': 1000,
        'pix_key_type': 'email',
        'pix_key': 'dono@exemplo.com',
    })
    assert r_pos.status_code == 201 and 'owner_match_reasons' not in r_pos.json() and 'owner_match_labels' not in r_pos.json()

    # M1 (delta): console-check do streamer (e do cupom) tambem nao devolve reasons/detail especifico para adm_restrito.
    for url in (
        f"/admin/streamers/{streamer['id']}/console-check?console_id={cid}",
        f"/admin/coupons/{coupon['id']}/console-check?console_id={cid}",
    ):
        chk = adm_restrito.get(url)
        assert chk.status_code == 200, chk.text
        body = chk.json()
        assert body['blocked'] is True and body['subcode'] == 'own_console'
        assert 'reasons' not in body and 'reason_labels' not in body, body
        assert body['detail'] == 'Cupom bloqueado neste console por regra de parceria.'

    # Admin com Financeiro + apenas usuarios (sem repasses) ve o aviso e os reasons no console-check.
    adm_usr, u_usr = admin_api('adm_fin_usr_583', role='admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': u_usr['id'], 'overrides': Jsonb({'menu:repasses': False})})
    r_usr = adm_usr.get(f"/admin/streamers/{streamer['id']}")
    assert r_usr.status_code == 200 and r_usr.json()['owner_match_reasons'] == ['pix_key']
    chk_usr = adm_usr.get(f"/admin/streamers/{streamer['id']}/console-check?console_id={cid}")
    assert chk_usr.status_code == 200 and chk_usr.json()['reasons'] == ['pix_key']

    # Admin com Financeiro + apenas repasses (sem usuarios) ve o aviso e os reasons no console-check.
    adm_rep, u_rep = admin_api('adm_fin_rep_583', role='admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': u_rep['id'], 'overrides': Jsonb({'menu:usuarios': False})})
    r_rep = adm_rep.get(f"/admin/streamers/{streamer['id']}")
    assert r_rep.status_code == 200 and r_rep.json()['owner_match_reasons'] == ['pix_key']
    chk_rep = adm_rep.get(f"/admin/streamers/{streamer['id']}/console-check?console_id={cid}")
    assert chk_rep.status_code == 200 and chk_rep.json()['reasons'] == ['pix_key']

    # Admin sem Financeiro nunca acessa /admin/streamers (403).
    adm_sem_fin, u_sem = admin_api('adm_sem_fin_m2b_583', role='admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': u_sem['id'], 'overrides': Jsonb({'menu:financeiro': False})})
    assert adm_sem_fin.get(f"/admin/streamers/{streamer['id']}").status_code == 403


def test_baixa1b_usuario_com_pix_sem_console_nao_dispara_aviso_falso(world, freeze):
    freeze(at(2, 7, 0))
    admin, _ = admin_api('chefe_b1b_583')
    # Usuario tem destino Pix cadastrado, mas NENHUM console (logo nao e proprietario de console).
    from app.core import security as sec
    import json as _json
    sem_console = make_user('so_pix_sem_console_583', roles=('client', 'owner'))
    with tx() as conn:
        conn.execute(
            """insert into owner_payout_destinations(user_id, kind, destination_enc, masked)
               values (%s, 'pix', %s, '••••om')""",
            (sem_console['id'], sec.encrypt(_json.dumps({'pix_key': 'pixsemconsole@exemplo.com'}))),
        )
    r = admin.post('/admin/streamers', json={
        'name': 'Streamer Sem Falso Positivo',
        'platforms': ['twitch'],
        'commission_bps': 1000,
        'owner_user_id': str(sem_console['id']),
        'email': sem_console['email'],
        'pix_key_type': 'email',
        'pix_key': 'pixsemconsole@exemplo.com',
    })
    assert r.status_code == 201, r.text
    assert r.json()['owner_match_reasons'] == [] and r.json()['owner_match_labels'] == []


def test_a1_checkout_com_pix_ilegivel_falha_fechado_nunca_aceita_cupom(world, freeze):
    """ALTA A1: com Pix do dono ou do streamer ilegivel, o checkout com cupom falha fechado e nunca concede desconto."""
    admin, streamer, _, owner = _setup_own_match(world, freeze, 'pix_key')
    with tx() as conn:
        conn.execute(
            "update owner_payout_destinations set destination_enc=%s where user_id=%s and kind='pix'",
            ('TOKEN_PIX_CORROMPIDO_ANTIFRAUDE!!!', owner['id']),
        )
    freeze(at(2, 8, 0))
    player = login(make_user('cliente_a1_fail_closed'))
    with pytest.raises(Exception):
        reserve(player, world, 10, coupon_code='FULANA10')
    with tx() as conn:
        assert not all_(conn, 'select 1 from reservations')
        assert not all_(conn, 'select 1 from coupon_redemptions')

    # Tambem falha fechado se o Pix do proprio streamer estiver ilegivel.
    with tx() as conn:
        conn.execute('update streamers set destination_enc=%s where id=%s',
                     ('TOKEN_STREAMER_CORROMPIDO!!!', streamer['id']))
    with pytest.raises(Exception):
        reserve(player, world, 10, coupon_code='FULANA10')
    with tx() as conn:
        assert not all_(conn, 'select 1 from reservations')
        assert not all_(conn, 'select 1 from coupon_redemptions')
    assert admin is not None
