"""Card 661 P1: descontos no repasse Pix, em banco descartável; nenhum Pix é executado."""
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app import worker
from app.core import timeutil
from app.core.db import all_, one, tx
from app.core.errors import AppError
from app.core.money import scrub_audit_row
from app.services import account_deletion, payout_discounts

from conftest import admin_api, at, login, make_user, pay, reserve
from test_card499_streamers import _buy, _commission, _payment, _play, _setup
from test_repasses import _console_do_dono, _real_sale


def _calendar(days=('2026-12-25', '2027-01-01')):
    with tx() as conn:
        conn.execute('''insert into global_settings(key,value) values ('streamer_review_holidays',%s)
                        on conflict (key) do update set value=excluded.value''', (Jsonb(list(days)),))


def _publish(since=None):
    """Marco de publicação das regras: só alcança fatos posteriores."""
    with tx() as conn:
        conn.execute("""insert into global_settings(key,value) values ('payout_discounts_since',%s)
                        on conflict (key) do update set value=excluded.value""",
                     (Jsonb((since or timeutil.now()).isoformat()),))


def _reversal(payment_id, status='charged_back'):
    with tx() as conn:
        conn.execute('update payments set status=%s where id=%s', (status, payment_id))
        conn.execute('''insert into payment_events(payment_id, from_status, to_status, source, created_at)
            values (%s,'approved',%s,'webhook',%s)''', (payment_id, status, timeutil.now()))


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


def _refund(rid, cents, completed_at=None, requested_at=None):
    done = completed_at or timeutil.now()
    with tx() as conn:
        payment = one(conn, 'select id from payments where reservation_id=%s', (rid,))
        return str(one(conn, '''insert into refunds(payment_id, reservation_id, amount_cents, status, reason,
                                                   completed_at, created_at)
            values (%s,%s,%s,'completed','teste 661',%s,%s) returning id''',
                       (payment['id'], rid, cents, done, requested_at or done))['id'])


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
    _publish()
    owner = make_user('dono661', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    player = login(make_user('jogador661'))
    first, second = _sale(world, freeze, player, 0), _sale(world, freeze, player, 20)
    freeze(at(9, 9, 0))
    worker.tick()
    admin, _ = admin_api('chefe661')
    assert _mark_paid(admin, _payout(first)).status_code == 200
    _calendar()
    freeze(at(9, 9, 1))                                              # o estorno acontece depois do Pix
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


def _streamer_paid(world, freeze):
    """Comissão da primeira venda já paga por Pix."""
    admin, streamer = _setup(world, freeze)
    _publish(at(1, 0, 0))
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
    freeze(at(9, 9, 1))
    return admin, streamer, first, url, body


def _second_streamer_sale(world, freeze):
    freeze(at(2, 8, 20))
    player = login(make_user('outro661'))
    second = reserve(player, world, 10, coupon_code='FULANA10').json()['id']
    assert pay(player, second).status_code == 200
    _real_sale(second)
    worker.tick()
    joined = player.post(f'/reservations/{second}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 25))
    assert player.post(f"/sessions/{joined['session_id']}/end").status_code == 200
    freeze(at(17, 9, 0))
    return second


def _streamer_item(admin, streamer, rid, source_type, source_id, cents):
    r = admin.post('/admin/payout-discounts', json={
        'beneficiary_kind': 'streamer', 'beneficiary_id': streamer['id'], 'reservation_id': rid,
        'source_type': source_type, 'source_id': source_id, 'amount_cents': cents,
        'reason': 'Venda estornada depois do Pix'})
    assert r.status_code == 201, r.text
    return r.json()['id']


def test_comissao_do_streamer_desconta_no_pix(world, freeze):
    admin, streamer, first, url, body = _streamer_paid(world, freeze)
    payment_id = _payment(first)['id']
    _reversal(payment_id)
    _notify(_streamer_item(admin, streamer, first, 'payment_reversal', str(payment_id), 300))

    second = _second_streamer_sale(world, freeze)
    admin, _ = admin_api('chefe661t')
    gross = admin.post(url, json={**body, 'idempotency_key': 'pix-661-b'})
    assert gross.status_code == 409 and gross.json()['current_amount_cents'] == 0, gross.text
    zero = admin.post(url, json={**body, 'expected_amount_cents': 0, 'idempotency_key': 'pix-661-b'})
    assert zero.status_code == 201, zero.text
    assert (zero.json()['payout']['amount_cents'], zero.json()['payout']['discount_cents']) == (0, 300)
    assert _commission(second)['status'] == 'paid'


def test_devolucao_e_retencao_que_se_anulam_sao_registradas(world, freeze):
    admin, streamer, first, url, body = _streamer_paid(world, freeze)
    returned = _streamer_item(admin, streamer, first, 'refund', _refund(first, 100), 100)
    charged = _streamer_item(admin, streamer, first, 'refund', _refund(first, 101), 100)
    with tx() as conn:
        conn.execute("update payout_discounts set status='released', applied_cents=100 where id=%s", (returned,))
        conn.execute("update payout_discounts set status='confirmed' where id=%s", (charged,))
    _second_streamer_sale(world, freeze)
    admin, _ = admin_api('chefe661u')
    r = admin.post(url, json={**body, 'idempotency_key': 'pix-661-c'})
    assert r.status_code == 201, r.text
    assert (_item(returned)['applied_cents'], _item(charged)['applied_cents']) == (0, 100)
    with tx() as conn:
        assert one(conn, '''select count(*) n from payout_discount_events
            where streamer_payout_id=%s''', (r.json()['payout']['id'],))['n'] == 2


def test_o_liquido_conferido_e_o_mesmo_que_e_gravado(world, freeze):
    """Aviso completo antes de o calendário existir: a conferência já enxerga o prazo que o registro enxerga."""
    owner, admin, first, second, refund_id = _scenario(world, freeze)
    item_id = _create(admin, owner, first, refund_id, 200).json()['id']
    _calendar(days=())
    _notify(item_id)
    assert _item(item_id)['status'] == 'pending_notice'
    _calendar()
    freeze(at(17, 9, 0))
    admin, _ = admin_api('chefe661c')
    payout = _payout(second)
    blocked = _mark_paid(admin, payout)
    assert blocked.status_code == 409 and blocked.json()['current_net_cents'] == payout['amount_cents'] - 200, blocked.text
    assert _mark_paid(admin, payout, expected_net_cents=payout['amount_cents'] - 200).status_code == 200
    after = _payout(second)
    assert (after['amount_cents'], after['discount_cents']) == (payout['amount_cents'] - 200, 200)
    assert _item(item_id)['applied_cents'] == 200


def test_evento_anterior_ao_pix_ou_repetido_por_outro_registro_e_recusado(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    old = _refund(first, 1, completed_at=at(9, 8, 0))                 # já entrou no valor do Pix
    assert _create(admin, owner, first, old, 1).json()['code'] == 'event_before_payment'
    assert _create(admin, owner, first, refund_id, 100).status_code == 201
    payment_id = _payment(first)['id']
    _reversal(payment_id, 'refunded')
    again = admin.post('/admin/payout-discounts', json={
        'beneficiary_kind': 'owner', 'beneficiary_id': str(owner['id']), 'reservation_id': first,
        'source_type': 'payment_reversal', 'source_id': str(payment_id), 'amount_cents': 100,
        'reason': 'Mesmo estorno por outro registro'})
    assert again.json()['code'] == 'discount_conflict', again.text


def test_falha_em_um_item_nao_para_o_job_de_prazos(world, freeze, monkeypatch):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    broken = _create(admin, owner, first, refund_id, 100).json()['id']
    healthy = _create(admin, owner, first, _refund(first, 1), 100).json()['id']
    _notify(broken)
    _notify(healthy)
    original = payout_discounts._refresh

    def fail_one(conn, item, now=None):
        if str(item['id']) == broken:
            raise RuntimeError('falha simulada')
        return original(conn, item, now)

    monkeypatch.setattr(payout_discounts, '_refresh', fail_one)
    freeze(at(17, 9, 0))
    assert payout_discounts.advance_due() == 1
    assert (_item(broken)['status'], _item(healthy)['status']) == ('open', 'confirmed')


def test_exclusao_de_conta_espera_contestacao_e_valor_retido(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    item_id = _create(admin, owner, first, refund_id, 200).json()['id']
    _notify(item_id)

    def blocked():
        with tx() as conn:
            return 'payout_discounts' in {i['code'] for i in account_deletion.impediments(conn, str(owner['id']))}

    assert not blocked()                                             # ainda sem nada retido
    with tx() as conn:
        payout_discounts.contest(conn, item_id, user_id=str(owner['id']), text='discordo do valor')
        payout_discounts.apply(conn, 'owner', str(owner['id']), 150)
    assert blocked()
    url = f'/admin/payout-discounts/{item_id}/decision'
    assert admin.post(url, json={'approved_cents': 50, 'note': 'parcial'}).status_code == 200
    assert blocked()                                                 # 100 ainda voltam à pessoa
    with tx() as conn:
        payout_discounts.apply(conn, 'owner', str(owner['id']), 0)
    assert not blocked()


def test_acesso_exportacao_e_protecao_das_tabelas(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    item_id = _create(admin, owner, first, refund_id, 100).json()['id']
    _notify(item_id)
    api = login(owner)
    assert api.get('/admin/payout-discounts').status_code == 403
    no_mfa = login(make_user('semmfa661', roles=('client', 'superadmin')))
    assert no_mfa.get('/admin/payout-discounts').status_code == 403
    assert api.post(f'/me/payout-discounts/{item_id}/contest', json={'text': 'discordo do valor'}).status_code == 200
    exported = api.get('/me/export').json()['descontos_no_repasse']
    assert [x['contest_text'] for x in exported] == ['discordo do valor']
    assert admin.post(f'/admin/payout-discounts/{item_id}/decision',
                      json={'approved_cents': 0, 'note': 'recusado'}).status_code == 200
    for column in ('decision_text', 'contest_text'):
        with pytest.raises(psycopg.errors.CheckViolation):
            with tx() as conn:
                conn.execute(f"update payout_discounts set {column}='outro texto' where id=%s", (item_id,))
    with tx() as conn:
        payout_discounts.scrub_user(conn, str(owner['id']))
        assert one(conn, 'select contest_text from payout_discounts where id=%s', (item_id,))['contest_text'] is None
        rows = all_(conn, '''select relrowsecurity from pg_class where relnamespace='public'::regnamespace
            and relname in ('payout_discounts','payout_discount_events')''')
    assert [r['relrowsecurity'] for r in rows] == [True, True]


def test_estorno_parcial_lancado_nao_impede_a_reversao_do_restante(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    paid = _payout(first)['amount_cents']
    assert _create(admin, owner, first, refund_id, 200).status_code == 201
    payment_id = _payment(first)['id']
    _reversal(payment_id)

    def rest(cents):
        return admin.post('/admin/payout-discounts', json={
            'beneficiary_kind': 'owner', 'beneficiary_id': str(owner['id']), 'reservation_id': first,
            'source_type': 'payment_reversal', 'source_id': str(payment_id), 'amount_cents': cents,
            'reason': 'Pagamento revertido depois do estorno parcial'})

    assert rest(paid - 199).json()['code'] == 'amount_exceeds_paid'
    r = rest(paid - 200)
    assert r.status_code == 201, r.text


def test_so_alcanca_fatos_posteriores_a_publicacao(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    with tx() as conn:
        conn.execute("delete from global_settings where key='payout_discounts_since'")
    assert _create(admin, owner, first, refund_id, 100).json()['code'] == 'discounts_not_published'
    url, body = '/admin/payout-discounts/publication', {'reason': 'Regras publicadas aos usuários'}
    staff, _ = admin_api('admin661p', role='admin')
    assert staff.post(url, json=body).status_code == 403
    freeze(at(9, 9, 2))
    published = admin.post(url, json=body)
    assert published.status_code == 200, published.text
    freeze(at(9, 9, 3))
    assert admin.post(url, json=body).json() == published.json()     # o marco não muda
    # Estorno posterior ao Pix, mas anterior à publicação.
    assert _create(admin, owner, first, refund_id, 100).json()['code'] == 'event_before_publication'
    assert _create(admin, owner, first, _refund(first, 1), 100).status_code == 201


PROOF = 'E1234567820261209090000000000661'


def _manual(api, item_id, cents, **extra):
    body = {'amount_cents': cents, 'reason': 'Sem nova venda para devolver', 'proof': PROOF, **extra}
    return api.post(f'/admin/payout-discounts/{item_id}/manual-return', json=body)


def test_acerto_manual_devolve_valor_retido_e_libera_a_exclusao(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    item_id = _create(admin, owner, first, refund_id, 200).json()['id']
    _notify(item_id)
    with tx() as conn:
        payout_discounts.contest(conn, item_id, user_id=str(owner['id']), text='discordo do valor')
        payout_discounts.apply(conn, 'owner', str(owner['id']), 150)
    assert _manual(admin, item_id, 150).json()['code'] == 'nothing_to_return'      # retenção ainda devida
    assert admin.post(f'/admin/payout-discounts/{item_id}/decision',
                      json={'approved_cents': 50, 'note': 'parcial'}).status_code == 200
    staff, _ = admin_api('admin661m', role='admin')
    assert _manual(staff, item_id, 100).status_code == 403
    assert _manual(admin, item_id, 100, proof=' ').status_code == 422
    wrong = _manual(admin, item_id, 150)
    assert wrong.json()['code'] == 'amount_changed' and wrong.json()['current_amount_cents'] == 100, wrong.text
    ok = _manual(admin, item_id, 100)
    assert ok.status_code == 200, ok.text
    assert ok.json()['applied_cents'] == 50
    assert _manual(admin, item_id, 100).json()['code'] == 'nothing_to_return'      # não devolve duas vezes
    with tx() as conn:
        event = one(conn, """select * from payout_discount_events where discount_id=%s
                             order by seq desc limit 1""", (item_id,))
        log = one(conn, """select * from audit_logs where action='payment.payout_discount_settled'
                           and record_id=%s""", (item_id,))
        assert 'payout_discounts' not in {i['code'] for i in account_deletion.impediments(conn, str(owner['id']))}
    assert (event['event'], event['cents'], event['owner_payout_id']) == ('returned', 100, None)
    assert log['actor_user_id'] and log['reason'] == 'Sem nova venda para devolver'
    assert log['details'] == {'amount_cents': 100, 'proof': PROOF}


def test_valor_do_desconto_nao_aparece_na_auditoria_mascarada(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    item_id = _retained(admin, owner, first, refund_id)
    assert _manual(admin, item_id, 100).status_code == 200
    with tx() as conn:
        rows = all_(conn, """select * from audit_logs where record_id=%s and action in
            ('payment.payout_discount_applied','payment.payout_discount_settled')""", (item_id,))
    assert len(rows) == 2
    for row in rows:
        shown = scrub_audit_row(row)['details']
        assert not {100, 150} & set(shown.values()), shown


def _retained(admin, owner, first, refund_id):
    """150 retidos, 50 devidos depois da decisão: 100 a devolver."""
    item_id = _create(admin, owner, first, refund_id, 200).json()['id']
    _notify(item_id)
    with tx() as conn:
        payout_discounts.contest(conn, item_id, user_id=str(owner['id']), text='discordo do valor')
        payout_discounts.apply(conn, 'owner', str(owner['id']), 150)
    assert admin.post(f'/admin/payout-discounts/{item_id}/decision',
                      json={'approved_cents': 50, 'note': 'parcial'}).status_code == 200
    return item_id


def test_comprovante_e_motivo_ficam_no_historico_depois_de_a_auditoria_expirar(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    item_id = _retained(admin, owner, first, refund_id)
    assert _manual(admin, item_id, 100).status_code == 200
    with tx() as conn:                                               # simula a retenção apagando a auditoria
        conn.execute('alter table audit_logs disable trigger audit_logs_no_update')
        conn.execute('delete from audit_logs where record_id=%s', (item_id,))
        conn.execute('alter table audit_logs enable trigger audit_logs_no_update')
    with tx() as conn:
        event = one(conn, """select * from payout_discount_events
            where discount_id=%s and manual_proof is not null""", (item_id,))
    assert (event['event'], event['cents'], event['manual_proof'], event['manual_reason']) == (
        'returned', 100, PROOF, 'Sem nova venda para devolver')


@pytest.mark.parametrize('extra', [
    {'proof': 'fulano@example.com'}, {'proof': '123.456.789-09'}, {'proof': '85999998888'},
    {'proof': 'Pix enviado para a conta'},
    {'reason': 'Enviado para fulano@example.com'}, {'reason': 'Chave 123.456.789-09 do titular'},
    {'reason': 'Telefone (85) 99999-8888'}])
def test_acerto_manual_recusa_dado_pessoal(world, freeze, extra):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    item_id = _retained(admin, owner, first, refund_id)
    assert _manual(admin, item_id, 100, **extra).status_code == 422
    assert _item(item_id)['applied_cents'] == 150


def test_motivo_com_data_e_codigo_da_venda_e_aceito(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    item_id = _retained(admin, owner, first, refund_id)
    r = _manual(admin, item_id, 100, reason='Venda de 09/12/2026 sem novo repasse')
    assert r.status_code == 200, r.text


def test_rotas_novas_exigem_superadmin_com_mfa(world, freeze):
    owner, admin, first, _, refund_id = _scenario(world, freeze)
    item_id = _retained(admin, owner, first, refund_id)
    publication = ('/admin/payout-discounts/publication', {'reason': 'Regras publicadas aos usuários'})
    no_mfa = login(make_user('semmfa661n', roles=('client', 'superadmin')))
    streamer_user = login(make_user('streamer661n', roles=('client',)))
    for api in (no_mfa, login(owner), streamer_user):
        assert api.post(publication[0], json=publication[1]).status_code == 403
        assert _manual(api, item_id, 100).status_code == 403
    assert _item(item_id)['applied_cents'] == 150


def test_acerto_manual_de_streamer(world, freeze):
    admin, streamer, first, _, _ = _streamer_paid(world, freeze)
    item_id = _streamer_item(admin, streamer, first, 'refund', _refund(first, 100), 100)
    with tx() as conn:
        conn.execute("update payout_discounts set status='released', applied_cents=100 where id=%s", (item_id,))
    r = _manual(admin, item_id, 100)
    assert r.status_code == 200, r.text
    assert r.json()['applied_cents'] == 0


def test_mesmo_comprovante_vale_para_a_mesma_pessoa_e_nao_para_outra(world, freeze):
    admin, streamer, first, _, _ = _streamer_paid(world, freeze)
    mine = [_streamer_item(admin, streamer, first, 'refund', _refund(first, cents), 100) for cents in (100, 101)]
    someone = make_user('outrapessoa661')
    with tx() as conn:
        other = str(one(conn, """insert into payout_discounts(beneficiary_kind, owner_user_id, reservation_id,
                source_type, source_id, reason, amount_cents, created_by)
            values ('owner', %s, %s, 'refund', %s, 'outra pessoa', 100, %s) returning id""",
                        (someone['id'], first, uuid.uuid4(), someone['id']))['id'])
    with tx() as conn:
        conn.execute("update payout_discounts set status='released', applied_cents=100 where id=any(%s::uuid[])",
                     ([*mine, other],))
    assert [_manual(admin, item_id, 100).status_code for item_id in mine] == [200, 200]
    assert _manual(admin, other, 100).json()['code'] == 'proof_in_use'


def test_incidente_iniciado_antes_da_publicacao_nao_gera_desconto(world, freeze):
    owner, admin, first, _, _ = _scenario(world, freeze)

    def incident(started_at):
        with tx() as conn:
            return str(one(conn, '''insert into service_incidents(console_id, reservation_id, kind, description,
                                       started_at, resolved_at)
                select console_id, id, 'console_failure', 'teste 661', %s, %s from reservations where id=%s
                returning id''', (started_at, timeutil.now(), first))['id'])

    def create(incident_id):
        return admin.post('/admin/payout-discounts', json={
            'beneficiary_kind': 'owner', 'beneficiary_id': str(owner['id']), 'reservation_id': first,
            'source_type': 'incident', 'source_id': incident_id, 'amount_cents': 100,
            'reason': 'Falha no console durante a venda'})

    assert create(incident(at(1, 0, 0))).json()['code'] == 'event_before_publication'
    r = create(incident(at(9, 9, 1)))
    assert r.status_code == 201, r.text


def test_estorno_pedido_antes_da_publicacao_nao_gera_desconto(world, freeze):
    owner, admin, first, _, _ = _scenario(world, freeze)
    old = _refund(first, 1, requested_at=at(1, 0, 0))
    assert _create(admin, owner, first, old, 1).json()['code'] == 'event_before_publication'
