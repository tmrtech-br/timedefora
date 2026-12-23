"""Card 503 (A5): listas do painel com total e páginas; sem `paged` o formato antigo continua."""
import pytest

from app.core.db import tx
from conftest import admin_api, at, login, make_user, pay, reserve


@pytest.mark.parametrize('path', ['/admin/reservations', '/admin/users', '/admin/payments', '/admin/refunds',
                                  '/admin/support/tickets', '/admin/audit'])
def test_lista_paginada_e_formato_antigo(world, path):
    api, _ = admin_api('chefe_paginas')
    old = api.get(path)
    assert old.status_code == 200, old.text
    assert isinstance(old.json(), list)
    page = api.get(path, params={'paged': 'true', 'page_size': 2})
    assert page.status_code == 200, page.text
    body = page.json()
    assert len(body['items']) <= 2 and body['total'] >= len(body['items'])


def test_usuarios_paginas_nao_se_repetem(world):
    api, _ = admin_api('chefe_paginas_2')
    for n in range(3):
        make_user(f'zzlista{n}')
    first = api.get('/admin/users', params={'paged': 'true', 'page_size': 2, 'q': 'zzlista'}).json()
    second = api.get('/admin/users', params={'paged': 'true', 'page_size': 2, 'offset': 2, 'q': 'zzlista'}).json()
    assert first['total'] == second['total'] == 3
    assert len(first['items']) == 2 and len(second['items']) == 1
    assert not {u['id'] for u in first['items']} & {u['id'] for u in second['items']}


def test_reservas_aceitam_datas_e_ordem(world):
    api, _ = admin_api('chefe_paginas_3')
    r = api.get('/admin/reservations', params={'paged': 'true', 'date_from': '2000-01-01', 'date_to': '2000-01-02', 'sort': 'code', 'direction': 'asc'})
    assert r.status_code == 200, r.text
    assert r.json() == {'items': [], 'total': 0}
    # coluna fora da lista não vira SQL: cai na ordem padrão
    assert api.get('/admin/reservations', params={'sort': 'r.id; drop table users'}).status_code == 200


def test_pagamentos_pendentes_filtrados_antes_de_paginar(world, freeze):
    freeze(at(2, 8))
    paid = login(make_user('pg_pago'))
    assert pay(paid, reserve(paid, world, 10, mode='scheduled', start_at=at(2, 9)).json()['id']).status_code == 200
    waiting = login(make_user('pg_espera'))
    rid = reserve(waiting, world, 10, mode='scheduled', start_at=at(2, 9, 30)).json()['id']
    with tx() as conn:
        conn.execute('''insert into payments(reservation_id, user_id, provider, method, amount_cents, status, idempotency_key)
                        select id, user_id, 'mercadopago', 'pix', total_cents, 'pending', 'pag-pendente' from reservations where id=%s''', (rid,))
    api, _ = admin_api('chefe_paginas_4')
    params = {'paged': 'true', 'page_size': 1, 'view': 'test'}
    every = api.get('/admin/payments', params=params).json()
    pending = api.get('/admin/payments', params={**params, 'pending': 'true'}).json()
    assert every['total'] == 2 and pending['total'] == 1
    assert [p['status'] for p in pending['items']] == ['pending']
