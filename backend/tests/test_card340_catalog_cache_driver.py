"""Card 340 C: caminho cacheado do catálogo com PostgreSQL descartável (TTL explícito > 0)."""
import pytest

from app.core.db import get_pool, tx
from app.services import catalog
from conftest import admin_api, Api


@pytest.fixture
def cached(monkeypatch):
    monkeypatch.setenv('CATALOG_CACHE_TTL_SECONDS', '60')
    catalog.invalidate_catalog_cache()
    yield
    catalog.invalidate_catalog_cache()


def slugs(api):
    response = api.get('/catalog/games')
    assert response.status_code == 200, response.text
    return {g['slug'] for g in response.json()}


def test_list_is_served_from_cache_until_invalidated(world, cached):
    api = Api()
    assert slugs(api) == {'gta-vi'}
    assert any(k[0] == 'main' and k[1] == 'games' for k in catalog._shared_cache)
    # Escrita fora dos helpers (sem invalidação) não aparece dentro do TTL: prova que o caminho cacheado é usado.
    with get_pool().connection() as conn:
        conn.execute("update games set status='draft' where slug='gta-vi'")
    assert slugs(api) == {'gta-vi'}
    catalog.invalidate_catalog_cache()
    assert slugs(api) == set()


def test_publish_and_unpublish_invalidate_immediately(world, cached):
    admin, _ = admin_api()
    anon = Api()
    gid = world['game']['id']
    assert slugs(anon) == {'gta-vi'}
    r = admin.patch(f'/admin/games/{gid}', json={'status': 'unpublished'})
    assert r.status_code == 200, r.text
    assert slugs(anon) == set()              # sem esperar o TTL
    r = admin.patch(f'/admin/games/{gid}', json={'status': 'published'})
    assert r.status_code == 200, r.text
    assert slugs(anon) == {'gta-vi'}


def test_raw_sql_assignment_cancel_invalidates(world, cached):
    admin, _ = admin_api()
    anon = Api()
    assert slugs(anon) == {'gta-vi'}
    r = admin.delete(f"/admin/assignments/{world['assignment']['id']}", json={'reason': 'Remover vínculo no editor'})
    assert r.status_code == 200, r.text
    assert slugs(anon) == set()              # update cru de console_game_assignments invalida após o commit


def test_game_delete_invalidates_after_commit(world, cached):
    admin, _ = admin_api()
    anon = Api()
    assert slugs(anon) == {'gta-vi'}
    r = admin.delete(f"/admin/games/{world['game']['id']}", json={'reason': 'Teste de cache do catálogo'})
    assert r.status_code == 200, r.text
    assert slugs(anon) == set()
