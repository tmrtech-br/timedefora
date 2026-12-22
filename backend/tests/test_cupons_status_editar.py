"""Cupons no admin: estado informado pelo servidor, edição segura e criação sem consulta por jogo."""
import psycopg

from app.core import timeutil
from app.core.db import insert, one, tx
from app.services import scheduling

from conftest import admin_api, at, login, make_user, reserve
from test_repasses import _console_do_dono


def _cupom(code, **extra):
    with tx() as conn:
        return insert(conn, 'coupons', {'code': code, 'discount_type': 'percent', 'discount_value': 10, **extra})


def test_grade_informa_o_estado_de_cada_cupom(world, freeze):
    api, _ = admin_api('chefe_estado')
    _cupom('ATIVO')
    _cupom('DESLIGADO', active=False, valid_until=at(1, 8))
    _cupom('VENCIDO', valid_until=at(2, 6))
    _cupom('FUTURO', valid_from=at(3, 8))
    _cupom('ESGOTADO', max_redemptions=1)
    player = login(make_user('jogador_estado'))
    freeze(at(2, 8, 0))
    assert reserve(player, world, 10, coupon_code='ESGOTADO').status_code == 201
    rows = {r['code']: r for r in api.get('/admin/coupons').json()}
    assert {code: r['state'] for code, r in rows.items()} == {
        'ATIVO': 'active', 'DESLIGADO': 'disabled', 'VENCIDO': 'expired', 'FUTURO': 'scheduled', 'ESGOTADO': 'exhausted'}
    # Reserva ainda não paga já ocupa o limite (mesma conta da aplicação), mas não é "uso".
    assert (rows['ESGOTADO']['used'], rows['ESGOTADO']['pending']) == (0, 1)


def test_edicao_valida_como_a_criacao_e_fica_auditada(world, freeze):
    api, chefe = admin_api('chefe_edicao')
    r = api.post('/admin/coupons', json={'code': 'EDITAR', 'discount_type': 'percent', 'discount_value': 10})
    assert r.status_code == 201 and (r.json()['state'], r.json()['used'], r.json()['pending']) == ('active', 0, 0)
    cid = r.json()['id']
    path = f'/admin/coupons/{cid}'
    for body in ({'max_redemptions': 0}, {'per_user_limit': 0}, {'per_user_limit': None}, {'active': None},
                 {'valid_until': at(1, 8).isoformat()}, {'description': 'x' * 201},
                 {'discount_value': 50}, {'discount_type': 'fixed'}, {'code': 'OUTRO'}, {'game_id': None}):
        assert api.patch(path, json=body).status_code == 422, body
    r = api.patch(path, json={'description': 'Lançamento', 'per_user_limit': 3, 'max_redemptions': 5,
                              'valid_until': at(10, 8).isoformat(), 'active': False})
    assert r.status_code == 200, r.text
    assert (r.json()['state'], r.json()['per_user_limit'], r.json()['discount_value']) == ('disabled', 3, 10)
    r = api.patch(path, json={'valid_until': None, 'max_redemptions': None, 'active': True})
    assert (r.json()['state'], r.json()['valid_until'], r.json()['max_redemptions']) == ('active', None, None)
    with tx() as conn:
        event = one(conn, "select * from audit_logs where action='coupon.updated_by_admin' and record_id=%s order by id desc limit 1", (cid,))
    assert str(event['actor_user_id']) == str(chefe['id'])
    assert event['details']['before']['active'] is False and event['details']['after']['active'] is True
    assert api.patch('/admin/coupons/00000000-0000-0000-0000-000000000000', json={'active': True}).status_code == 404
    operador, _ = admin_api('operador_cupom', role='operator')
    assert operador.patch(path, json={'active': False}).status_code == 403


def test_edicao_nao_muda_o_preco_de_reserva_existente(world, freeze):
    api, _ = admin_api('chefe_preco')
    cid = _cupom('PRECO', discount_value=10)['id']
    freeze(at(2, 8, 0))
    r = reserve(login(make_user('jogador_preco')), world, 10, coupon_code='PRECO')
    assert r.status_code == 201
    assert api.patch(f'/admin/coupons/{cid}', json={'active': False, 'max_redemptions': 1}).status_code == 200
    with tx() as conn:
        res = one(conn, 'select discount_cents, total_cents from reservations where id=%s', (r.json()['id'],))
    assert (res['discount_cents'], res['total_cents']) == (300, 2700)


def test_criar_cupom_fixo_nao_consulta_o_banco_por_jogo(world, monkeypatch):
    api, _ = admin_api('chefe_lote')
    with tx() as conn:
        for i in range(25):
            insert(conn, 'games', {'slug': f'jogo-{i}', 'title': f'Jogo {i}', 'status': 'published', 'min_minutes': 10, 'max_minutes': 120})
    calls = []
    original = psycopg.Cursor.execute

    def counting(self, query, *args, **kwargs):
        calls.append(str(query))
        return original(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, 'execute', counting)
    r = api.post('/admin/coupons', json={'code': 'LOTE', 'discount_type': 'fixed', 'discount_value': 100})
    monkeypatch.undo()
    assert r.status_code == 201, r.text
    assert len(calls) <= 30, len(calls)


def test_teto_do_cupom_fixo_igual_ao_maior_preco_ofertado(world, freeze):
    """O cálculo em lote precisa dar o mesmo resultado da oferta por jogo, inclusive com tarifa de proprietário."""
    _console_do_dono(world, make_user('dono_lote', roles=('client', 'owner')))
    freeze(at(2, 8, 0))
    with tx() as conn:
        games = conn.execute('select * from games').fetchall()
        for lowest in (10, 30, 60):
            expected = max((o['price_cents'] for g in games for o in scheduling.offered_minutes(conn, g)
                            if o['minutes'] >= lowest), default=None)
            assert scheduling.highest_offer_cents(conn, games, lowest) == expected, lowest
    assert timeutil.now() == at(2, 8, 0)


def test_entrada_fora_do_formato_responde_422(world):
    api, _ = admin_api('chefe_formato')
    novo = {'code': 'FORMATO', 'discount_type': 'percent', 'discount_value': 10}
    huge = 3_000_000_000
    invalid = ({'valid_until': '2027-01-01T10:00:00'}, {'max_redemptions': huge}, {'per_user_limit': huge})
    for body in (*invalid, {'valid_from': '2027-01-01T10:00:00'}, {'min_minutes': huge}, {'discount_value': huge}):
        assert api.post('/admin/coupons', json={**novo, **body}).status_code == 422, body
    path = f"/admin/coupons/{_cupom('FORMATOOK')['id']}"
    for body in invalid:
        assert api.patch(path, json=body).status_code == 422, body
