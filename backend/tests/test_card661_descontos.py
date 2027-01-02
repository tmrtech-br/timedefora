"""Card 661 P1: descontos no repasse Pix, em banco descartável; nenhum Pix é executado."""
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app import worker
from app.core.db import all_, one, tx
from app.core.errors import AppError
from app.services import payout_discounts

from conftest import admin_api, at, login, make_user, pay, reserve
from test_card499_streamers import _buy, _commission, _payment, _play, _setup
from test_repasses import _console_do_dono, _real_sale


def _calendar():
    with tx() as conn:
        conn.execute('''insert into global_settings(key,value) values ('streamer_review_holidays',%s)
                        on conflict (key) do update set value=excluded.value''',
                     (Jsonb(['2026-12-25', '2027-01-01']),))


def _sale(world, freeze, player, minute):
    freeze(at(2, 8, minute))
    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    _real_sale(rid)
    worker.tick()
    joined = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, minute + 5))
    assert player.post(f"/sessions/{joined['session_id']}/end").status_code == 200
    return rid


def _refund(rid, cents):
    with tx() as conn:
        payment = one(conn, 'select id from payments where reservation_id=%s', (rid,))
        return str(one(conn, '''insert into refunds(payment_id, reservation_id, amount_cents, status, reason)
            values (%s,%s,%s,'completed','teste 661') returning id''', (payment['id'], rid, cents))['id'])


def _payout(rid):
    with tx() as conn:
        return one(conn, '''select p.* from owner_payouts p join owner_settlements st on st.id=p.settlement_id
                            where st.reservation_id=%s''', (rid,))


def _item(item_id):
    with tx() as conn:
        return one(conn, 'select * from payout_discounts where id=%s', (item_id,))


def _mark_paid(admin, payout, **extra):
    return admin.post(f"/admin/owner-payouts/{payout['id']}/mark-paid", json={'notes': 'Pix', **extra})


def _scenario(world, freeze):
    """Duas vendas do mesmo proprietário; a primeira já paga por Pix e depois estornada."""
    freeze(at(2, 7, 0))
    owner = make_user('dono661', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    player = login(make_user('jogador661'))
    first, second = _sale(world, freeze, player, 0), _sale(world, freeze, player, 20)
    freeze(at(9, 9, 0))
    worker.tick()
    admin, _ = admin_api('chefe661')
    assert _mark_paid(admin, _payout(first)).status_code == 200
    _calendar()
    refund_id = _refund(first, 1000)
    return owner, admin, first, second, refund_id


def _create(admin, owner, rid, refund_id, cents):
    return admin.post('/admin/payout-discounts', json={
        'beneficiary_kind': 'owner', 'beneficiary_id': str(owner['id']), 'reservation_id': rid,
        'source_type': 'refund', 'source_id': refund_id, 'amount_cents': cents,
        'reason': 'Venda estornada depois do Pix'})


def _notify(item_id):
    with tx() as conn:
        payout_discounts.register_portal_notice(conn, item_id)
        payout_discounts.register_email_sent(conn, item_id)


def test_estorno_depois_do_pix_desconta_do_proximo_repasse(world, freeze):
    owner, admin, first, second, refund_id = _scenario(world, freeze)
    paid = _payout(first)['amount_cents']
    r = _create(admin, owner, first, refund_id, paid)
    assert r.status_code == 201, r.text
    item_id = r.json()['id']
    assert _create(admin, owner, first, refund_id, paid).json()['id'] == item_id   # repetição não duplica
    assert _create(admin, owner, first, refund_id, paid - 1).json()['code'] == 'discount_conflict'
    _notify(item_id)
    item = _item(item_id)
    assert item['status'] == 'open' and item['contest_due'] == at(16, 9).date()

    freeze(at(17, 9, 0))
    admin, _ = admin_api('chefe661b')
    payout = _payout(second)
    net = payout['amount_cents'] - paid
    blocked = _mark_paid(admin, payout)
    assert blocked.status_code == 409 and blocked.json()['code'] == 'discount_pending', blocked.text
    row = next(x for x in admin.get('/admin/owner-payouts').json() if x['id'] == str(payout['id']))
    assert (row['pending_discount_cents'], row['net_cents']) == (paid, net)
    assert _mark_paid(admin, payout, expected_net_cents=net).status_code == 200
    after = _payout(second)
    assert (after['status'], after['amount_cents'], after['discount_cents']) == ('paid', net, paid)
    assert _item(item_id)['applied_cents'] == paid
    with tx() as conn:
        assert payout_discounts.apply(conn, 'owner', str(owner['id']), 10_000) == 0   # já compensado


def test_desconto_maior_que_o_pago_ou_de_outra_venda_e_recusado(world, freeze):
    owner, admin, first, second, refund_id = _scenario(world, freeze)
    paid = _payout(first)['amount_cents']
    assert _create(admin, owner, first, refund_id, paid + 1).json()['code'] == 'amount_exceeds_paid'
    assert _create(admin, owner, second, refund_id, 1).json()['code'] == 'invalid_source'
    other = str(uuid.uuid4())
    assert _create(admin, owner, first, other, 1).json()['code'] == 'invalid_source'


def test_so_superadmin_cria_e_decide(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    staff, _ = admin_api('admin661', role='admin')
    assert _create(staff, owner, first, refund_id, 1).status_code == 403
    item_id = _create(admin, owner, first, refund_id, 1).json()['id']
    r = staff.post(f'/admin/payout-discounts/{item_id}/decision', json={'approved_cents': 0, 'note': 'recusado'})
    assert r.status_code == 403


def test_contestacao_retem_e_decisao_parcial(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    item_id = _create(admin, owner, first, refund_id, 200).json()['id']
    api = login(owner)
    assert api.get('/me/payout-discounts').json() == []              # ainda sem aviso no portal
    _notify(item_id)
    assert [x['id'] for x in api.get('/me/payout-discounts').json()] == [item_id]
    intruder = login(make_user('intruso661'))
    body = {'text': 'O estorno não foi por minha falha'}
    assert intruder.post(f'/me/payout-discounts/{item_id}/contest', json=body).status_code == 404
    assert api.post(f'/me/payout-discounts/{item_id}/contest', json=body).status_code == 200
    assert api.post(f'/me/payout-discounts/{item_id}/contest', json=body).status_code == 200
    item = _item(item_id)
    assert item['status'] == 'contested' and item['decision_due'] == at(23, 9).date()
    with tx() as conn:
        assert payout_discounts.apply(conn, 'owner', str(owner['id']), 150) == 150   # retido, saldo parcial
    url = f'/admin/payout-discounts/{item_id}/decision'
    assert admin.post(url, json={'approved_cents': 201, 'note': 'acima'}).status_code == 422
    assert admin.post(url, json={'approved_cents': 50, 'note': 'parcial'}).status_code == 200
    assert admin.post(url, json={'approved_cents': 50, 'note': 'parcial'}).status_code == 200
    assert admin.post(url, json={'approved_cents': 60, 'note': 'outra'}).json()['code'] == 'not_contested'
    with tx() as conn:
        assert payout_discounts.apply(conn, 'owner', str(owner['id']), 150) == -100   # devolve o excedente
    assert _item(item_id)['applied_cents'] == 50


def test_prazos_de_contestacao_e_de_decisao(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    late = _create(admin, owner, first, refund_id, 100).json()['id']
    _notify(late)
    second_refund = _refund(first, 1)
    contested = _create(admin, owner, first, second_refund, 100).json()['id']
    _notify(contested)
    with tx() as conn:
        payout_discounts.contest(conn, contested, user_id=str(owner['id']), text='discordo do valor')
        payout_discounts.apply(conn, 'owner', str(owner['id']), 100)
    freeze(at(17, 0, 0))
    with pytest.raises(AppError) as error:
        with tx() as conn:
            payout_discounts.contest(conn, late, user_id=str(owner['id']), text='fora do prazo')
    assert error.value.code == 'contest_window_closed'
    freeze(at(24, 0, 0))                                             # passou o prazo de 23/12
    assert payout_discounts.advance_due() == 2
    assert payout_discounts.advance_due() == 0
    assert _item(late)['status'] == 'confirmed'
    assert _item(contested)['status'] == 'released'
    with tx() as conn:
        # Devolve os 100 retidos do item liberado, que entram no que sobrou para o confirmado.
        assert payout_discounts.apply(conn, 'owner', str(owner['id']), 0) == 0
    assert (_item(contested)['applied_cents'], _item(late)['applied_cents']) == (0, 100)


def test_repasses_concorrentes_nao_descontam_duas_vezes(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    item_id = _create(admin, owner, first, refund_id, 200).json()['id']
    _notify(item_id)
    freeze(at(17, 9, 0))

    def run(_):
        with tx() as conn:
            return payout_discounts.apply(conn, 'owner', str(owner['id']), 150)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(run, range(2))) == [50, 150]
    assert _item(item_id)['applied_cents'] == 200


def test_historico_e_item_nao_sao_alterados(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    item_id = _create(admin, owner, first, refund_id, 100).json()['id']
    _notify(item_id)
    with tx() as conn:
        events = [e['event'] for e in all_(conn, '''select event from payout_discount_events
                  where discount_id=%s order by seq''', (item_id,))]
    assert events == ['created', 'portal_visible', 'email_sent', 'opened']
    for sql in ('delete from payout_discount_events where discount_id=%s',
                'delete from payout_discounts where id=%s',
                'update payout_discounts set amount_cents=1 where id=%s'):
        with pytest.raises(psycopg.errors.CheckViolation):
            with tx() as conn:
                conn.execute(sql, (item_id,))


def test_comissao_do_streamer_desconta_no_pix(world, freeze):
    admin, streamer = _setup(world, freeze)
    player, first, _ = _buy(world, freeze)
    _play(freeze, player, first)
    _real_sale(first)
    freeze(at(9, 9, 0))
    admin, _ = admin_api('chefe661s')
    url = f"/admin/streamers/{streamer['id']}/payouts"
    pix_at = admin.get(f"/admin/streamers/{streamer['id']}").json()['pix_updated_at']
    body = {'expected_amount_cents': 300, 'expected_pix_updated_at': pix_at, 'notes': 'Pix', 'idempotency_key': 'pix-661-a'}
    assert admin.post(url, json=body).status_code == 201
    assert _commission(first)['status'] == 'paid'
    _calendar()
    with tx() as conn:
        conn.execute("update payments set status='charged_back' where id=%s", (_payment(first)['id'],))
    r = admin.post('/admin/payout-discounts', json={
        'beneficiary_kind': 'streamer', 'beneficiary_id': streamer['id'], 'reservation_id': first,
        'source_type': 'payment_reversal', 'source_id': str(_payment(first)['id']), 'amount_cents': 300,
        'reason': 'Pagamento contestado depois do Pix'})
    assert r.status_code == 201, r.text
    _notify(r.json()['id'])

    freeze(at(2, 8, 20))
    second_player = login(make_user('outro661'))
    second = reserve(second_player, world, 10, coupon_code='FULANA10').json()['id']
    assert pay(second_player, second).status_code == 200
    _real_sale(second)
    worker.tick()
    joined = second_player.post(f'/reservations/{second}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 25))
    assert second_player.post(f"/sessions/{joined['session_id']}/end").status_code == 200
    freeze(at(17, 9, 0))
    admin, _ = admin_api('chefe661t')
    gross = admin.post(url, json={**body, 'idempotency_key': 'pix-661-b'})
    assert gross.status_code == 409 and gross.json()['current_amount_cents'] == 0, gross.text
    zero = admin.post(url, json={**body, 'expected_amount_cents': 0, 'idempotency_key': 'pix-661-b'})
    assert zero.status_code == 201, zero.text
    assert (zero.json()['payout']['amount_cents'], zero.json()['payout']['discount_cents']) == (0, 300)
    assert _commission(second)['status'] == 'paid'
