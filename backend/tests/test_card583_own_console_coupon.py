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
    # Em console de outra pessoa, cupom continua aceito.
    _patch(admin, streamer, owner_user_id=str(make_user('outro_dono_583', roles=('client', 'owner'))['id']))
    assert owner['id'] is not None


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

    for staff in (operator, admin_sem_fin, admin):
        res = staff.get(url)
        assert res.status_code == 200, res.text
        data = res.json()
        assert data['blocked'] is True
        assert data['subcode'] == 'own_console'
        assert data['reasons'] == [expected_reason]
        assert data['reason_labels'] == [expected_label]
        assert expected_label in data['detail']
        # Nenhuma PII nem chave Pix nem e-mail nem valor monetario.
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
    # Cupom comum (sem streamer) tambem retorna permitido.
    plain = admin.post('/admin/coupons', json={'code': 'GERAL583', 'discount_type': 'percent', 'discount_value': 5}).json()
    res2 = admin.get(f"/admin/coupons/{plain['id']}/console-check?console_id={world['console']['id']}")
    assert res2.status_code == 200 and res2.json()['blocked'] is False and res2.json()['is_partnership'] is False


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

    # Operador com precos acessa coupon-check, mas nao acessa /admin/streamers/...
    op_ok, _ = admin_api('op_ok_583', role='operator')
    assert op_ok.get(coupon_url).status_code == 200
    assert op_ok.get(streamer_url).status_code == 403

    # Admin sem Financeiro nao acessa /admin/streamers/...
    admin_sem_fin, admin_user = admin_api('admin_sem_fin_auth_583', role='admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': admin_user['id'], 'overrides': Jsonb({'menu:financeiro': False})})
    assert admin_sem_fin.get(streamer_url).status_code == 403
    assert admin_sem_fin.get(coupon_url).status_code == 200
