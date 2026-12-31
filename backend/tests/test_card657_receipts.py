"""Card 657 (pacote 4): comprovante de reembolso do jogador e venda com reembolso do proprietário e do streamer."""
from datetime import date

from app.core.db import one, tx
from app.services import refund_receipts

from conftest import admin_api, at, login, make_user, pay, reserve
from test_card499_streamers import _coupon
from test_card597_streamer_s1 import _accept, _linked
from test_card657_refund_policy import _age_payment, _bought, _cancel
from test_repasses import _console_do_dono


def test_prazo_de_cinco_dias_uteis_pula_fim_de_semana_e_feriado():
    assert refund_receipts.deadline(at(2, 10)) == date(2026, 12, 9)            # quarta -> quarta
    assert refund_receipts.deadline(at(23, 10)) == date(2026, 12, 31)          # Natal não conta
    assert refund_receipts.deadline(at(5, 10, month=2, year=2027)) == date(2027, 2, 16)   # Carnaval


def test_comprovante_de_50_porcento_com_protocolo_e_so_do_dono(world, freeze):
    api, rid = _bought(world, freeze)
    freeze(at(2, 8))
    assert _cancel(api, rid, expected_refund_cents=2500).status_code == 200
    with tx() as conn:   # o padrão da coluna usa o relógio real do banco, não o do teste
        conn.execute('update refunds set created_at=%s', (at(2, 8),))
    listed = api.get(f'/me/refunds?reservation_id={rid}')
    assert listed.status_code == 200, listed.text
    [row] = listed.json()
    assert api.get('/me/refunds').json() == [row]
    one_row = api.get(f"/me/refunds/{row['id']}").json()
    assert one_row == row
    assert row['protocol'] == f"RB-2026-{row['id'].replace('-', '')[:10].upper()}"
    assert (row['amount_cents'], row['paid_cents'], row['retained_cents']) == (2500, 5000, 2500)
    assert row['kind'] == 'cancellation' and 'retidos' in row['rule']
    assert row['provider'] == 'simulated' and row['deadline_on'] == '2026-12-09'
    assert row['overdue'] is False

    other = login(make_user('outro657'))
    assert other.get(f"/me/refunds/{row['id']}").status_code == 404
    assert other.get(f'/me/refunds?reservation_id={rid}').json() == []

    with tx() as conn:
        conn.execute("update refunds set status='processing', completed_at=null where id=%s", (row['id'],))
    freeze(at(10, 9))
    with tx() as conn:
        rows = refund_receipts.for_player(conn, one(conn, 'select user_id from reservations where id=%s', (rid,))['user_id'])
    assert rows[0]['overdue'] is True


def test_motivo_escrito_pela_equipe_nao_sai_no_comprovante(world, freeze):
    api, rid = _bought(world, freeze)
    freeze(at(2, 8))
    assert _cancel(api, rid, expected_refund_cents=2500).status_code == 200
    with tx() as conn:
        conn.execute("update refunds set reason='nota interna', cancellation_request_id=null")
    [row] = api.get('/me/refunds').json()
    assert row['kind'] == 'other' and row['retained_cents'] is None
    assert 'nota interna' not in str(row)


def test_proprietario_e_streamer_veem_a_venda_com_reembolso_sem_o_jogador(world, freeze):
    owner = make_user('dono657r', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    admin, _ = admin_api('adm657r')
    streamer, _, streamer_api = _linked(admin, 'st657r')
    assert _accept(streamer_api).status_code == 200
    assert _coupon(admin, streamer, code='PARCEIRO657').status_code == 201
    api, rid = _bought(world, freeze, coupon_code='PARCEIRO657')
    freeze(at(2, 8))
    with tx() as conn:
        paid = one(conn, 'select amount_cents from payments where reservation_id=%s', (rid,))['amount_cents']
    assert _cancel(api, rid, expected_refund_cents=paid - paid // 2).status_code == 200

    res = login(owner).get('/owner/refund-sales')
    assert res.status_code == 200, res.text
    [sale] = res.json()
    assert (sale['sale_cents'], sale['refund_cents'], sale['part_cents'], sale['platform_cents']) == (
        paid, paid - paid // 2, 0, paid // 2)
    assert sale['what'] == 'Jogador cancelou em cima da hora'
    assert not {'user_id', 'username', 'code', 'reservation_code'} & set(sale)

    res = streamer_api.get('/streamer/refund-sales')
    assert res.status_code == 200, res.text
    assert [s['refund_cents'] for s in res.json()] == [paid - paid // 2]

    # ausência fica de fora até a regra do card 654 existir
    with tx() as conn:
        conn.execute("update reservations set status='no_show' where id=%s", (rid,))
    assert login(owner).get('/owner/refund-sales').json() == []
