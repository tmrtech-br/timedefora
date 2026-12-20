"""Card 425: cupom nunca passa da parte da plataforma e o repasse usa o preço cheio."""
from app import worker
from app.core.db import insert, one, tx

from conftest import admin_api, at, login, make_user, pay, reserve
from test_repasses import _console_do_dono


def _cupom(code, kind, value):
    with tx() as conn:
        insert(conn, 'coupons', {'code': code, 'discount_type': kind, 'discount_value': value})


def test_criacao_recusa_desconto_acima_da_parte_da_plataforma(world):
    api, _ = admin_api('chefe_cupom')                      # parcela padrão do proprietário: 30%

    def criar(code, kind, value):
        return api.post('/admin/coupons', json={'code': code, 'discount_type': kind, 'discount_value': value})

    r = criar('PCT71', 'percent', 71)
    assert r.status_code == 422 and 'parte da plataforma' in r.text
    assert criar('PCT70', 'percent', 70).status_code == 201
    # Maior pacote: R$ 50,00; parte da plataforma: R$ 35,00.
    r = criar('FIXO3501', 'fixed', 3501)
    assert r.status_code == 422 and 'parte da plataforma' in r.text
    assert criar('FIXO3500', 'fixed', 3500).status_code == 201


def test_aplicacao_no_console_do_dono(world, freeze):
    owner = make_user('dono_cupom', roles=('client', 'owner'))
    _console_do_dono(world, owner)                         # R$ 1,00/min: 10 min = R$ 10,00
    _cupom('ACIMA', 'fixed', 701)
    _cupom('LIMITE', 'fixed', 700)
    freeze(at(2, 8, 0))
    player = login(make_user('jogador_cupom'))
    r = reserve(player, world, 10, coupon_code='ACIMA')
    assert r.status_code == 422 and 'parte da plataforma' in r.text
    r = reserve(player, world, 10, coupon_code='LIMITE')
    assert r.status_code == 201 and r.json()['total_cents'] == 300
    rid = r.json()['id']
    assert pay(player, rid).status_code == 200
    worker.tick()
    j = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{j['session_id']}/end").status_code == 200
    with tx() as conn:
        st = one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))
    assert (st['base_cents'], st['owner_cents'], st['status']) == (1000, 300, 'eligible')


def test_console_da_plataforma_aceita_cupom_de_100_por_cento(world, freeze):
    _cupom('GRATIS', 'percent', 100)
    freeze(at(2, 8, 0))
    r = reserve(login(make_user('jogador_gratis')), world, 10, coupon_code='GRATIS')
    assert r.status_code == 201 and r.json()['total_cents'] == 0
