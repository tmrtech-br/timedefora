"""Testes de integração do BUG-0093: JSON idêntico, redução de queries e expiração de cache."""
from datetime import timedelta

import psycopg

from app.core import timeutil
from app.core.db import all_, tx
from app.routers.play import _reservation_view
from app.services import scheduling
from conftest import at, login, make_user, pay, reserve


def _count_queries(monkeypatch):
    counter = {'count': 0}
    orig_execute = psycopg.Connection.execute

    def counted_execute(self, query, params=None, *args, **kwargs):
        counter['count'] += 1
        return orig_execute(self, query, params, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, 'execute', counted_execute)
    return counter


def test_me_reservations_batch_queries_and_exact_json(world, freeze, monkeypatch):
    u = make_user('jogador_lote')
    api = login(u)
    for idx in range(5):
        r = reserve(api, world, 10)
        assert r.status_code == 201, r.text
        if idx < 2:
            assert pay(api, r.json()['id']).status_code == 200

    counter = _count_queries(monkeypatch)
    resp = api.get('/me/reservations')
    assert resp.status_code == 200, resp.text
    items = resp.json()
    assert len(items) == 5
    # Sem N+1: 5 reservas não disparam 6*5=30 consultas extras (auth + 5 consultas em lote).
    assert counter['count'] <= 12

    with tx() as conn:
        rows = all_(conn, 'select * from reservations where user_id=%s order by starts_at desc limit 200', (u['id'],))
        expected = [_reservation_view(conn, row) for row in rows]

    assert len(items) == len(expected)
    for got, exp in zip(items, expected):
        got_cmp = {k: v for k, v in got.items() if k != 'server_time'}
        exp_cmp = {k: v for k, v in exp.items() if k != 'server_time'}
        assert got_cmp == exp_cmp


def test_availability_summary_cache_and_query_count(world, freeze, monkeypatch):
    u1 = make_user('jogador_c1')
    u2 = make_user('jogador_c2')
    api1 = login(u1)
    api2 = login(u2)
    r1 = reserve(api1, world, 10)
    assert r1.status_code == 201, r1.text
    assert pay(api1, r1.json()['id']).status_code == 200

    scheduling.clear_availability_cache()
    counter = _count_queries(monkeypatch)
    with tx() as conn:
        first = scheduling.availability_summary(conn, world['game'], viewer_id=u1['id'])
    first_queries = counter['count']
    # Sem busca binária no banco: número pequeno e fixo de consultas (medido na CI: 24; antes crescia por console e por duração).
    assert first_queries <= 30
    assert first['consoles'][0]['queue'][0]['is_me'] is True
    assert first['consoles'][0]['packages']

    # Segundo usuário dentro de 5s usa o cache (sem consultas extras de disponibilidade) e sem vazar is_me.
    counter['count'] = 0
    with tx() as conn:
        second = scheduling.availability_summary(conn, world['game'], viewer_id=u2['id'])
    # set_config + revalidação dos vínculos (BUG-316); nenhum recálculo de disponibilidade.
    assert counter['count'] == 2
    assert second['consoles'][0]['queue'][0]['is_me'] is False
    assert second['consoles'][0]['packages'] == first['consoles'][0]['packages']

    # Após 6s o cache expira e recalcula no banco.
    freeze(timeutil.now() + timedelta(seconds=6))
    counter['count'] = 0
    with tx() as conn:
        refreshed = scheduling.availability_summary(conn, world['game'], viewer_id=u1['id'])
    assert counter['count'] >= first_queries
    assert refreshed['consoles'][0]['queue'][0]['is_me'] is True
