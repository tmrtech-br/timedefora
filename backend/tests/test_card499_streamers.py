"""Card 499: parcerias com streamers (cupom, comissão sobre o preço cheio, retenção e repasse manual)."""
import threading
import time
import uuid

import pytest
from psycopg.types.json import Jsonb

from app import migrate, worker
from app.core.db import all_, insert, one, tx
from app.services import payments, sessions, streamer_commissions

from conftest import admin_api, at, login, make_user, pay, reserve, publish_absence_terms
from test_repasses import _console_do_dono, _real_sale

PIX = {'pix_key_type': 'email', 'pix_key': 'streamer@exemplo.com'}


def _streamer(api, name='Fulana', bps=1000, **extra):
    r = api.post('/admin/streamers', json={'name': name, 'platforms': ['twitch', 'kick'], 'commission_bps': bps,
                                           **PIX, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def _coupon(api, streamer, code='FULANA10', kind='percent', value=10, **extra):
    return api.post('/admin/coupons', json={'code': code, 'discount_type': kind, 'discount_value': value,
                                            'streamer_id': streamer['id'], 'per_user_limit': 50, **extra})


def _buy(world, freeze, *, coupon='FULANA10', username='cliente_st'):
    freeze(at(2, 8, 0))
    player = login(make_user(username))
    r = reserve(player, world, 10, coupon_code=coupon)
    assert r.status_code == 201, r.text
    rid = r.json()['id']
    assert pay(player, rid).status_code == 200
    return player, rid, r.json()


def _play(freeze, player, rid):
    worker.tick()
    j = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{j['session_id']}/end").status_code == 200


def _commission(rid):
    with tx() as conn:
        return one(conn, 'select * from streamer_commissions where reservation_id=%s', (rid,))


def _payment(rid):
    with tx() as conn:
        return one(conn, 'select * from payments where reservation_id=%s', (rid,))


def _setup(world, freeze, *, owned=False, kind='percent', value=10, bps=1000):
    if owned:
        _console_do_dono(world, make_user('dono_st', roles=('client', 'owner')))     # 10 min = R$ 10,00
    freeze(at(2, 7, 0))
    admin, _ = admin_api('chefe_st')
    streamer = _streamer(admin, bps=bps)
    r = _coupon(admin, streamer, kind=kind, value=value)
    assert r.status_code == 201, r.text
    return admin, streamer


def test_console_de_proprietario_com_cupom_percentual(world, freeze):
    _setup(world, freeze, owned=True)
    player, rid, reservation = _buy(world, freeze)
    assert reservation['total_cents'] == 900
    _play(freeze, player, rid)
    st = _commission(rid)
    assert (st['base_cents'], st['amount_cents'], st['status']) == (1000, 100, 'eligible')
    with tx() as conn:
        owner = one(conn, 'select owner_cents from owner_settlements where reservation_id=%s', (rid,))
    assert owner['owner_cents'] == 300
    assert 900 - owner['owner_cents'] - st['amount_cents'] == 500


def test_console_da_plataforma_com_cupom_fixo(world, freeze):
    _setup(world, freeze, kind='fixed', value=500)                 # pacote de 10 min: R$ 30,00
    player, rid, reservation = _buy(world, freeze)
    assert reservation['total_cents'] == 2500
    _play(freeze, player, rid)
    assert (_commission(rid)['amount_cents'], _commission(rid)['status']) == (300, 'eligible')


@pytest.mark.parametrize(('base', 'bps', 'total', 'refunded', 'expected'), [
    (1000, 1000, 900, 0, 100),
    (999, 1000, 999, 0, 100),        # 99,9 arredonda para cima
    (1005, 1000, 1005, 0, 101),      # meio centavo arredonda para cima
    (1000, 333, 900, 0, 33),
    (1000, 1000, 900, 450, 50),      # metade devolvida: metade da comissão
    (1000, 1000, 900, 300, 67),
    (1000, 1000, 900, 900, 0),
    (0, 1000, 0, 0, 0),
])
def test_arredondamento_em_centavos(base, bps, total, refunded, expected):
    assert streamer_commissions.commission_cents(base, bps, total, refunded) == expected


@pytest.mark.parametrize(('refund', 'amount', 'status'), [(450, 50, 'eligible'), (900, 0, 'cancelled')])
def test_reembolso_parcial_e_total(world, freeze, refund, amount, status):
    _setup(world, freeze, owned=True)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.create_refund(conn, _payment(rid)['id'], refund, 'teste', None)
    assert (_commission(rid)['amount_cents'], _commission(rid)['status']) == (amount, status)


def _approve_cancellation(admin, player, rid, refund_cents):
    r = player.post(f'/reservations/{rid}/cancel', json={'reason': 'desisti da compra'})
    assert r.status_code == 200, r.text
    with tx() as conn:
        crid = one(conn, 'select id from cancellation_requests where reservation_id=%s', (rid,))['id']
    r = admin.post(f'/admin/cancellation-requests/{crid}/decide',
                   json={'approve': True, 'notes': 'aprovado', 'refund_cents': refund_cents})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize(('refund_cents', 'amount', 'status'), [
    (90, 90, 'eligible'),          # devolução parcial: proporcional ao que ficou
    (0, 100, 'eligible'),          # nada devolvido: comissão cheia
    (None, 0, 'cancelled'),        # devolução total
])
def test_cancelamento_aprovado_segue_o_dinheiro(world, freeze, refund_cents, amount, status):
    admin, _ = _setup(world, freeze, owned=True)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)                   # encerrada antes do fim por conta própria: comissão cheia
    assert _commission(rid)['amount_cents'] == 100
    _approve_cancellation(admin, player, rid, refund_cents)
    assert (_commission(rid)['amount_cents'], _commission(rid)['status']) == (amount, status)


def _incident(admin, rid, **resolution):
    r = admin.post('/admin/incidents', json={'reservation_id': rid, 'kind': 'other', 'description': 'queda de imagem'})
    assert r.status_code == 201, r.text
    assert _commission(rid)['status'] == 'held'
    r = admin.post(f"/admin/incidents/{r.json()['id']}/resolve", json={'compensation': 'none', **resolution})
    assert r.status_code == 200 and r.json()['ok'], r.text


def test_incidente_resolvido_em_console_da_plataforma_libera_a_comissao(world, freeze):
    admin, _ = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    _incident(admin, rid)
    st = _commission(rid)
    assert (st['amount_cents'], st['status'], st['hold_reason']) == (300, 'eligible', None)


@pytest.mark.parametrize(('approved', 'amount', 'status'), [(150, 50, 'eligible'), (0, 0, 'cancelled')])
def test_valor_aprovado_no_incidente_reduz_a_comissao_na_mesma_proporcao(world, freeze, approved, amount, status):
    admin, _ = _setup(world, freeze, owned=True)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    _incident(admin, rid, owner_fault='console', owner_approved_cents=approved, compensation_notes='falha do console')
    assert (_commission(rid)['amount_cents'], _commission(rid)['status']) == (amount, status)


def _reschedule_and_play(freeze, player, rid):
    r = player.post(f'/reservations/{rid}/reschedule', json={})
    assert r.status_code in (200, 201), r.text
    with tx() as conn:
        new = str(one(conn, 'select id from reservations where rescheduled_from=%s', (rid,))['id'])
    worker.tick()
    r = player.post(f'/reservations/{new}/join', json={'input_device': 'gamepad'})
    assert r.status_code == 200, r.text
    freeze(at(2, 8, 25))
    assert player.post(f"/sessions/{r.json()['session_id']}/end").status_code == 200
    return new


def test_remarcacao_antes_de_jogar_mantem_a_comissao_da_venda(world, freeze):
    _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    with tx() as conn:
        conn.execute("update reservations set status='needs_resolution' where id=%s", (rid,))
    freeze(at(2, 8, 15))
    new = _reschedule_and_play(freeze, player, rid)
    st = _commission(rid)
    assert (st['base_cents'], st['amount_cents'], st['status']) == (3000, 300, 'eligible')
    with tx() as conn:
        leaf = one(conn, 'select id from game_sessions where reservation_id=%s', (new,))
        assert one(conn, 'select count(*) n from streamer_commissions', ())['n'] == 1
    assert st['session_id'] == leaf['id']


def test_remarcacao_depois_de_falha_leva_a_comissao_para_a_nova_sessao(world, freeze):
    admin, _ = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    worker.tick()
    j = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 2))
    with tx() as conn:
        session = one(conn, 'select * from game_sessions where id=%s', (j['session_id'],))
        sessions.end_session(conn, session, 'failure')
    assert _commission(rid)['status'] == 'held'
    freeze(at(2, 8, 15))
    new = _reschedule_and_play(freeze, player, rid)
    assert _commission(rid)['status'] == 'held'          # o incidente da falha continua aberto
    with tx() as conn:
        iid = one(conn, 'select id from service_incidents where reservation_id=%s', (rid,))['id']
    r = admin.post(f'/admin/incidents/{iid}/resolve', json={'compensation': 'none'})
    assert r.status_code == 200, r.text
    st = _commission(rid)
    assert (st['amount_cents'], st['status']) == (300, 'eligible')
    with tx() as conn:
        assert st['session_id'] == one(conn, 'select id from game_sessions where reservation_id=%s', (new,))['id']


def test_ausencia_gera_metade_da_comissao(world, freeze):
    _setup(world, freeze)
    publish_absence_terms(at(1, 12, 0))
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        conn.execute("update game_sessions set end_reason='no_show' where reservation_id=%s", (rid,))
        conn.execute("insert into session_events(session_id, event_type) select id, 'absence_policy_657' from game_sessions where reservation_id=%s", (rid,))
        streamer_commissions.refresh(conn, rid)
    assert (_commission(rid)['amount_cents'], _commission(rid)['status']) == (150, 'eligible')


def test_chargeback_retem_e_admin_libera_com_motivo(world, freeze):
    admin, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'charged_back', 'webhook')
    _real_sale(rid)
    st = _commission(rid)
    assert (st['amount_cents'], st['status']) == (300, 'held') and 'chargeback' in st['hold_reason']
    queue = admin.get('/admin/streamers/commissions/review').json()
    assert [q['id'] for q in queue] == [str(st['id'])]
    url = f"/admin/streamers/commissions/{st['id']}/release"
    assert admin.post(url, json={'reason': '', 'expected_version': st['version'],
                                 'idempotency_key': 'chave-0001'}).status_code == 422
    body = {'reason': 'contestação ganha', 'expected_version': st['version'], 'idempotency_key': 'chave-0001'}
    r = admin.post(url, json=body)
    assert r.status_code == 200 and r.json()['commission']['status'] == 'eligible', r.text
    assert admin.post(url, json=body).json()['idempotent'] is True
    freeze(at(9, 8, 6))                                        # 7 dias desde a aprovação do pagamento
    detail = admin.get(f"/admin/streamers/{streamer['id']}").json()
    assert detail['available_cents'] == 300


def test_estorno_no_provedor_retem_e_rejeicao_e_definitiva(world, freeze):
    admin, _ = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        payments.apply_status(conn, _payment(rid)['id'], 'refunded', 'webhook')
    st = _commission(rid)
    assert st['status'] == 'held'
    r = admin.post(f"/admin/streamers/commissions/{st['id']}/reject",
                   json={'reason': 'dinheiro devolvido', 'expected_version': st['version'],
                         'idempotency_key': 'chave-0002'})
    assert r.status_code == 200, r.text
    with tx() as conn:
        streamer_commissions.refresh(conn, rid)
    assert _commission(rid)['status'] == 'rejected'


def test_libera_em_7_dias_e_repasse_manual_idempotente(world, freeze):
    admin, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    _real_sale(rid)
    url = f"/admin/streamers/{streamer['id']}/payouts"
    body = {'expected_amount_cents': 300, 'expected_pix_updated_at': admin.get(f"/admin/streamers/{streamer['id']}").json()['pix_updated_at'], 'notes': 'Pix do banco', 'idempotency_key': 'pagamento-1'}
    freeze(at(9, 7, 59))                                           # 6 dias e 23h59: ainda não
    row = admin.get('/admin/streamers').json()['items'][0]
    assert (row['available_cents'], row['pending_cents'], row['receivable_cents']) == (0, 300, 300)
    assert admin.post(url, json=body).json()['code'] == 'nothing_to_pay'
    freeze(at(9, 8, 0))
    r = admin.post(url, json={**body, 'expected_amount_cents': 299})
    assert r.status_code == 409 and r.json()['code'] == 'amount_changed', r.text
    r = admin.post(url, json=body)
    assert r.status_code == 201 and r.json()['payout']['amount_cents'] == 300, r.text
    assert admin.post(url, json=body).json()['idempotent'] is True
    assert _commission(rid)['status'] == 'paid'
    with tx() as conn:
        assert one(conn, 'select count(*) n from streamer_payouts', ())['n'] == 1
        actions = {a['action'] for a in all_(conn, "select action from audit_logs where action like 'streamer.%%'")}
    assert {'streamer.created', 'streamer.payout_paid', 'streamer.commission_changed'} <= actions
    row = admin.get('/admin/streamers').json()['items'][0]
    assert (row['receivable_cents'], row['paid_cents'], row['coupons_used']) == (0, 300, 1)


def test_pagamento_simulado_nunca_entra_no_repasse(world, freeze):
    admin, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    freeze(at(3, 9, 0))
    row = admin.get('/admin/streamers').json()['items'][0]
    assert (row['available_cents'], row['receivable_cents']) == (0, 0)


def test_um_cupom_ativo_por_streamer(world, freeze):
    admin, streamer = _setup(world, freeze)
    r = _coupon(admin, streamer, code='OUTRO')
    assert r.status_code == 409 and r.json()['code'] == 'streamer_has_active_coupon', r.text
    first = next(c for c in admin.get('/admin/coupons').json() if c['code'] == 'FULANA10')
    assert first['streamer_name'] == 'Fulana'
    assert admin.patch(f"/admin/coupons/{first['id']}", json={'active': False}).status_code == 200
    assert _coupon(admin, streamer, code='OUTRO').status_code == 201
    r = admin.patch(f"/admin/coupons/{first['id']}", json={'active': True})
    assert r.status_code == 409 and r.json()['code'] == 'streamer_has_active_coupon', r.text


def test_desconto_mais_comissao_nao_passa_da_parte_da_plataforma(world, freeze):
    admin, streamer = _setup(world, freeze, owned=True)
    r = admin.post('/admin/streamers', json={'name': 'Cara', 'platforms': ['youtube'], 'commission_bps': 7001})
    assert r.status_code == 422, r.text                             # proprietário leva 30%
    other = _streamer(admin, name='Beltrano', bps=2000)
    assert _coupon(admin, other, code='CINQUENTA1', value=51).status_code == 422
    assert _coupon(admin, other, code='CINQUENTA', value=50).status_code == 201


def test_pausado_recusa_o_cupom_e_exclusao_preserva_historico(world, freeze):
    admin, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    assert admin.patch(f"/admin/streamers/{streamer['id']}", json={'status': 'paused'}).status_code == 200
    freeze(at(2, 8, 20))
    r = reserve(login(make_user('outro_cliente')), world, 10, coupon_code='FULANA10')
    assert r.status_code == 422, r.text
    r = admin.delete(f"/admin/streamers/{streamer['id']}")
    assert r.json() == {'ok': True, 'archived': True}, r.text
    assert admin.get('/admin/streamers').json()['items'] == []
    assert _commission(rid)['amount_cents'] == 300
    fresh = _streamer(admin, name='Sem Movimento')
    assert _coupon(admin, fresh, code='NOVO').status_code == 201
    assert admin.delete(f"/admin/streamers/{fresh['id']}").json() == {'ok': True, 'archived': False}


def test_cadastro_valida_nome_unico_pix_limites_e_permissao(world, freeze):
    freeze(at(2, 7, 0))
    admin, _ = admin_api('chefe_val')
    _streamer(admin)
    base = {'name': 'Nova', 'platforms': ['twitch'], 'commission_bps': 500}
    for bad in ({'name': ' fulana '}, {'platforms': []}, {'platforms': ['orkut']}, {'notes': 'x' * 501},
                {'pix_key': 'sem-tipo@exemplo.com'}, {'pix_key_type': 'cpf', 'pix_key': '11111111111'},
                {'channel_url': 'http://inseguro'}):
        r = admin.post('/admin/streamers', json={**base, **bad})
        assert r.status_code in (409, 422), (bad, r.text)
    player = login(make_user('curioso'))
    assert player.get('/admin/streamers').status_code == 403
    assert player.get(f'/admin/streamers/{uuid.uuid4()}').status_code == 403


def test_rls_nas_tabelas_novas():
    with tx() as conn:
        rows = all_(conn, """select relname, relrowsecurity from pg_class where relnamespace='public'::regnamespace
                             and relkind='r' and relname like 'streamer%%'""")
        policies = all_(conn, """select tablename, policyname from pg_policies where schemaname='public'
                                  and tablename in ('streamer_review_holds', 'streamer_review_history',
                                    'streamer_review_basis','streamer_review_calendar_corrections','streamer_review_auto_releases',
                                    'streamer_partnerships', 'streamer_partnership_events', 'streamer_partnership_notes',
                                    'streamer_fraud_holds', 'streamer_release_proofs')""")
        grants = all_(conn, """select c.relname, a.privilege_type from pg_class c
            cross join lateral aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) a
            left join pg_roles r on r.oid=a.grantee
            where c.relnamespace='public'::regnamespace
              and c.relname in ('streamer_review_holds','streamer_review_history','streamer_review_basis',
                                'streamer_review_calendar_corrections','streamer_review_auto_releases',
                                'streamer_partnerships', 'streamer_partnership_events', 'streamer_partnership_notes',
                                'streamer_fraud_holds', 'streamer_release_proofs')
              and (a.grantee=0 or r.rolname in ('anon','authenticated'))""")
    expected = {'streamers', 'streamer_payouts', 'streamer_commissions', 'streamer_commission_decisions',
                'streamer_invites', 'streamer_retention_notices', 'streamer_applications',
                'streamer_application_events', 'streamer_rejection_reasons', 'streamer_terms_notices',
                'streamer_review_holds', 'streamer_review_history', 'streamer_review_basis',
                'streamer_review_calendar_corrections', 'streamer_review_auto_releases', 'streamer_release_proofs',
                'streamer_partnerships', 'streamer_partnership_events', 'streamer_partnership_notes', 'streamer_fraud_holds'}
    assert {r['relname'] for r in rows} == expected
    assert all(r['relrowsecurity'] for r in rows)
    assert not policies  # Sem políticas, RLS nega acesso aos papéis sujeitos a ela.
    assert not grants   # Nenhum acesso direto de PUBLIC, anon ou authenticated.


def test_editar_comissao_e_reativar_cupom_revalidam_os_100_por_cento(world, freeze):
    admin, streamer = _setup(world, freeze, value=60)
    url = f"/admin/streamers/{streamer['id']}"
    r = admin.patch(url, json={'commission_bps': 7000})
    assert r.status_code == 422 and r.json()['code'] == 'coupon_exceeds_platform_cut', r.text
    coupon = admin.get('/admin/coupons').json()[0]
    assert admin.patch(f"/admin/coupons/{coupon['id']}", json={'active': False}).status_code == 200
    assert admin.patch(url, json={'commission_bps': 7000}).status_code == 200
    r = admin.patch(f"/admin/coupons/{coupon['id']}", json={'active': True})
    assert r.status_code == 422 and r.json()['code'] == 'coupon_exceeds_platform_cut', r.text


def test_arquivado_com_saldo_fica_na_grade_e_cupom_dele_nao_reativa(world, freeze):
    admin, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    _real_sale(rid)
    assert admin.delete(f"/admin/streamers/{streamer['id']}").json()['archived'] is True
    listing = admin.get('/admin/streamers').json()
    assert [(i['status'], i['receivable_cents']) for i in listing['items']] == [('archived', 300)]
    assert listing['totals']['receivable_cents'] == 300
    coupon = admin.get('/admin/coupons').json()[0]
    r = admin.patch(f"/admin/coupons/{coupon['id']}", json={'active': True})
    assert r.status_code == 409 and r.json()['code'] == 'streamer_archived', r.text


def test_cupom_de_streamer_exige_permissao_financeira(world, freeze):
    freeze(at(2, 7, 0))
    admin, _ = admin_api('chefe_perm')
    streamer = _streamer(admin)
    assert _coupon(admin, streamer).status_code == 201
    limited, user = admin_api('precos_apenas', role='admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': user['id'], 'overrides': Jsonb({'menu:financeiro': False})})
    coupon = limited.get('/admin/coupons').json()[0]
    assert _coupon(limited, streamer, code='NAOPODE', active=False).status_code == 403
    assert limited.patch(f"/admin/coupons/{coupon['id']}", json={'active': False}).status_code == 403
    assert limited.delete(f"/admin/coupons/{coupon['id']}").status_code == 403
    assert limited.post('/admin/coupons', json={'code': 'COMUM', 'discount_type': 'percent',
                                                'discount_value': 5}).status_code == 201


def test_documento_da_migracao_exige_autorizacao_backup_e_ordem():
    doc = (migrate.MIGRATIONS_DIR / '127_parcerias_streamers.md').read_text(encoding='utf-8')
    for needed in ('autorização do dono', 'backup', 'antes de atualizar o código', 'dev.py', 'sem sessão ativa'):
        assert needed in doc, needed


def _fail_and_reschedule(world, freeze, *, owned=False):
    """Sessão cai por falha, o cliente remarca; o incidente da original segue aberto."""
    admin, streamer = _setup(world, freeze, owned=owned)
    player, rid, _ = _buy(world, freeze)
    _real_sale(rid)
    worker.tick()
    j = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 2))
    with tx() as conn:
        sessions.end_session(conn, one(conn, 'select * from game_sessions where id=%s', (j['session_id'],)), 'failure')
    freeze(at(2, 8, 15))
    r = player.post(f'/reservations/{rid}/reschedule', json={})
    assert r.status_code in (200, 201), r.text
    with tx() as conn:
        new = str(one(conn, 'select id from reservations where rescheduled_from=%s', (rid,))['id'])
    return admin, streamer, player, rid, new


def _resolve(admin, rid, **resolution):
    with tx() as conn:
        iid = one(conn, 'select id from service_incidents where reservation_id=%s', (rid,))['id']
    r = admin.post(f'/admin/incidents/{iid}/resolve', json={'compensation': 'none', **resolution})
    assert r.status_code == 200 and r.json()['ok'], r.text


def _play_replacement(freeze, player, new):
    worker.tick()
    r = player.post(f'/reservations/{new}/join', json={'input_device': 'gamepad'})
    assert r.status_code == 200, r.text
    freeze(at(2, 8, 25))
    assert player.post(f"/sessions/{r.json()['session_id']}/end").status_code == 200


def test_remarcada_ainda_nao_jogada_nao_libera_nem_paga(world, freeze):
    admin, streamer, player, rid, new = _fail_and_reschedule(world, freeze)
    _resolve(admin, rid)
    st = _commission(rid)
    assert st['status'] == 'held' and st['hold_reason'] == 'Aguardando a sessão remarcada.'
    r = admin.post(f"/admin/streamers/commissions/{st['id']}/release",
                   json={'reason': 'adiantar', 'expected_version': st['version'], 'idempotency_key': 'chave-n1-01'})
    assert r.status_code == 409 and r.json()['code'] == 'release_blocked', r.text
    freeze(at(3, 9, 0))                                        # passou de 24 h da sessão que falhou
    assert admin.get(f"/admin/streamers/{streamer['id']}").json()['available_cents'] == 0


def test_remarcada_jogada_libera(world, freeze):
    admin, _, player, rid, new = _fail_and_reschedule(world, freeze)
    _resolve(admin, rid)
    _play_replacement(freeze, player, new)
    st = _commission(rid)
    assert (st['amount_cents'], st['status'], st['hold_reason']) == (300, 'eligible', None)


@pytest.mark.parametrize('by_admin', [True, False])
def test_remarcada_cancelada_sem_jogar_fica_retida(world, freeze, by_admin):
    admin, _, player, rid, new = _fail_and_reschedule(world, freeze)
    _resolve(admin, rid)
    if by_admin:
        r = admin.post(f'/admin/reservations/{new}/cancel', json={'reason': 'cliente pediu', 'refund': False})
    else:
        # Perto do horário o pedido vai para análise; o admin aprova sem devolução.
        assert player.post(f'/reservations/{new}/cancel', json={'reason': 'não vou jogar'}).status_code == 200
        assert _commission(rid)['status'] == 'held'
        with tx() as conn:
            crid = one(conn, 'select id from cancellation_requests where reservation_id=%s', (new,))['id']
        r = admin.post(f'/admin/cancellation-requests/{crid}/decide',
                       json={'approve': True, 'notes': 'aprovado', 'refund_cents': 0})
    assert r.status_code == 200, r.text
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (new,))['status'] == 'cancelled'
    st = _commission(rid)
    assert st['status'] == 'held' and 'não foi jogada' in st['hold_reason'], st


def test_ausencia_na_remarcada_de_falha_total_paga_metade(world, freeze):
    publish_absence_terms(at(1, 12, 0))
    admin, _, player, rid, new = _fail_and_reschedule(world, freeze)
    with tx() as conn:                                          # falha total: nada foi jogado
        conn.execute('update game_sessions set seconds_used=0, first_connected_at=null where reservation_id=%s', (rid,))
    _resolve(admin, rid)
    worker.tick()
    with tx() as conn:
        sessions.end_session(conn, one(conn, 'select * from game_sessions where reservation_id=%s', (new,)), 'no_show')
    assert (_commission(rid)['amount_cents'], _commission(rid)['status']) == (150, 'eligible')


@pytest.mark.parametrize('approved', [0, 150])
def test_valor_aprovado_na_falha_nao_reduz_venda_entregue_na_remarcada(world, freeze, approved):
    admin, _, player, rid, new = _fail_and_reschedule(world, freeze, owned=True)
    _play_replacement(freeze, player, new)
    _resolve(admin, rid, owner_fault='console', owner_approved_cents=approved, compensation_notes='falha do console')
    assert (_commission(rid)['amount_cents'], _commission(rid)['status']) == (100, 'eligible')


def test_valor_aprovado_zero_na_propria_remarcada_zera(world, freeze):
    admin, _, player, rid, new = _fail_and_reschedule(world, freeze, owned=True)
    _play_replacement(freeze, player, new)
    _resolve(admin, rid, owner_fault='console', owner_approved_cents=150, compensation_notes='falha do console')
    r = admin.post('/admin/incidents', json={'reservation_id': new, 'kind': 'other', 'description': 'caiu de novo'})
    assert r.status_code == 201, r.text
    _resolve(admin, new, owner_fault='console', owner_approved_cents=0, compensation_notes='falha do console')
    assert (_commission(rid)['amount_cents'], _commission(rid)['status']) == (0, 'cancelled')


def test_primeira_comissao_pela_remarcada_nao_trava_com_evento_na_original(world, freeze):
    _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    with tx() as conn:
        conn.execute("update reservations set status='needs_resolution' where id=%s", (rid,))
    freeze(at(2, 8, 15))
    assert player.post(f'/reservations/{rid}/reschedule', json={}).status_code in (200, 201)
    with tx() as conn:
        new = str(one(conn, 'select id from reservations where rescheduled_from=%s', (rid,))['id'])
    worker.tick()
    j = player.post(f'/reservations/{new}/join', json={'input_device': 'gamepad'}).json()
    with tx() as conn:                                          # sessão encerrada, comissão ainda não criada
        conn.execute("update game_sessions set status='ended', ended_at=%s, end_reason='time_up' where id=%s",
                     (at(2, 8, 25), j['session_id']))
        conn.execute("update reservations set status='completed' where id=%s", (new,))
    errors = []

    def from_replacement():
        try:
            with tx() as conn:
                streamer_commissions.refresh(conn, new)
        except Exception as error:                              # noqa: BLE001 - o teste confere abaixo
            errors.append(error)

    thread = threading.Thread(target=from_replacement)
    with tx() as payment:
        payment.execute('select 1 from reservations where id=%s for update', (rid,))
        thread.start()
        for _ in range(100):
            with tx() as watcher:
                if one(watcher, """select 1 from pg_stat_activity where datname=current_database()
                                   and wait_event_type='Lock'""", ()):
                    break
            time.sleep(0.05)
        streamer_commissions.refresh(payment, rid)
    thread.join(10)
    assert not thread.is_alive() and not errors, errors
    assert _commission(rid)['status'] == 'eligible'


@pytest.mark.parametrize(('owned', 'full'), [(False, 300), (True, 100)])
def test_ausencia_na_reposicao_de_queda_parcial_mantem_a_comissao_cheia(world, freeze, owned, full):
    admin, _ = _setup(world, freeze, owned=owned)
    player, rid, _ = _buy(world, freeze)
    _real_sale(rid)
    worker.tick()
    j = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 10))
    with tx() as conn:                                          # 8 min jogados, 2 perdidos por queda
        conn.execute('update game_sessions set uncredited_seconds=120 where id=%s', (j['session_id'],))
        sessions.end_session(conn, one(conn, 'select * from game_sessions where id=%s', (j['session_id'],)), 'time_up')
        conn.execute('update game_sessions set seconds_used=480 where id=%s', (j['session_id'],))
    freeze(at(2, 8, 15))
    r = player.post(f'/reservations/{rid}/reschedule', json={})
    assert r.status_code in (200, 201), r.text
    with tx() as conn:
        new = str(one(conn, 'select id from reservations where rescheduled_from=%s', (rid,))['id'])
        assert one(conn, 'select minutes from reservations where id=%s', (new,))['minutes'] == 2
    _resolve(admin, rid, **({'owner_fault': 'console', 'compensation_notes': 'queda'} if owned else {}))
    worker.tick()
    with tx() as conn:
        sessions.end_session(conn, one(conn, 'select * from game_sessions where reservation_id=%s', (new,)), 'no_show')
    st = _commission(rid)
    assert (st['amount_cents'], st['status'], st['session_id']) == (full, 'eligible', uuid.UUID(j['session_id']))
    if owned:
        with tx() as conn:
            assert one(conn, 'select owner_cents from owner_settlements where reservation_id=%s',
                       (rid,))['owner_cents'] == 300
