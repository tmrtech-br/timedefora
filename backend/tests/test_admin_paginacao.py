"""Card 503 (A5): listas do painel com total e páginas; sem `paged` o formato antigo continua."""
import pytest

from conftest import admin_api, make_user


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
        make_user(f'pagina_{n}')
    first = api.get('/admin/users', params={'paged': 'true', 'page_size': 2, 'q': 'pagina_'}).json()
    second = api.get('/admin/users', params={'paged': 'true', 'page_size': 2, 'offset': 2, 'q': 'pagina_'}).json()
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
