"""Card 499: parcerias com streamers (cupom, comissão sobre o preço cheio, retenção e repasse manual)."""
import uuid

import pytest

from app import worker
from app.core.db import all_, insert, one, tx
from app.services import payments, streamer_commissions

from conftest import admin_api, at, login, make_user, pay, reserve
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


def test_desistencia_zera_a_comissao(world, freeze):
    _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    assert _commission(rid)['amount_cents'] == 300
    with tx() as conn:
        r = one(conn, 'select user_id from reservations where id=%s', (rid,))
        insert(conn, 'cancellation_requests', {'reservation_id': rid, 'user_id': r['user_id'], 'reason': 'desisti',
                                               'status': 'approved'})
        streamer_commissions.refresh(conn, rid)
    assert (_commission(rid)['amount_cents'], _commission(rid)['status']) == (0, 'cancelled')


def test_ausencia_nao_gera_comissao(world, freeze):
    _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    with tx() as conn:
        conn.execute("update game_sessions set end_reason='no_show' where reservation_id=%s", (rid,))
        streamer_commissions.refresh(conn, rid)
    assert (_commission(rid)['amount_cents'], _commission(rid)['status']) == (0, 'cancelled')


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
    freeze(at(3, 8, 6))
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


def test_libera_em_24_horas_e_repasse_manual_idempotente(world, freeze):
    admin, streamer = _setup(world, freeze)
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    _real_sale(rid)
    url = f"/admin/streamers/{streamer['id']}/payouts"
    body = {'expected_amount_cents': 300, 'notes': 'Pix do banco', 'idempotency_key': 'pagamento-1'}
    freeze(at(3, 8, 4))                                            # 23h59: ainda não
    row = admin.get('/admin/streamers').json()['items'][0]
    assert (row['available_cents'], row['pending_cents'], row['receivable_cents']) == (0, 300, 300)
    assert admin.post(url, json=body).json()['code'] == 'nothing_to_pay'
    freeze(at(3, 8, 5))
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
        rows = all_(conn, """select relrowsecurity from pg_class where relnamespace='public'::regnamespace
                             and relkind='r' and relname like 'streamer%%'""")
    assert len(rows) == 4 and all(r['relrowsecurity'] for r in rows)
