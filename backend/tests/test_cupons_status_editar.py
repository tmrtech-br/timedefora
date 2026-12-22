"""Cupons no admin: criação sem consulta ao banco por jogo."""
import psycopg

from app.core import timeutil
from app.core.db import insert, one, tx
from app.services import scheduling

from conftest import admin_api, at, make_user
from test_repasses import _console_do_dono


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
