"""PostgreSQL e HTTP reais do ambiente descartável da CI; fornecedores sempre falsos."""
import pytest

from conftest import Api, admin_api, login, make_user
from app.core.db import audit_event, insert, one, tx
from app.services import title_catalog as catalog


@pytest.fixture(autouse=True)
def clean_catalog(database):
    with tx() as conn:
        conn.execute('truncate game_title_catalog')
    yield
    with tx() as conn:
        conn.execute('truncate game_title_catalog')


def add_title(conn, name, external_id, source='igdb'):
    return insert(conn, 'game_title_catalog', {'name': name, 'name_folded': catalog.fold(name),
                  'source': source, 'external_id': str(external_id), 'platforms': ['PS4', 'PS5']})


def test_search_accent_prefix_pagination_dedupe_and_literal_wildcards():
    with tx() as conn:
        for i, name in enumerate(['The War', 'Wár', 'Pokémon', '100% Fun', 'Score_1']):
            add_title(conn, name, i)
        add_title(conn, 'WAR', 'duplicate', 'rawg')
        assert catalog.search_catalog(conn, 'WÁR', 1, 0) == {'titles': ['Wár'], 'total': 2, 'has_more': True}
        assert catalog.search_catalog(conn, 'war', 1, 1)['titles'] == ['The War']
        assert catalog.search_catalog(conn, 'POKEMON', 10, 0)['titles'] == ['Pokémon']
        assert catalog.search_catalog(conn, 'pokémon', 10, 0)['titles'] == ['Pokémon']
        assert catalog.search_catalog(conn, '%', 10, 0)['titles'] == ['100% Fun']
        assert catalog.search_catalog(conn, '_', 10, 0)['titles'] == ['Score_1']
        assert catalog.search_catalog(conn, 'war', 10, 0, ['war'])['titles'] == ['The War']


def test_public_route_system_first_and_catalog_beyond_5000():
    user_api = login(make_user('catalog_reader'))
    with tx() as conn:
        insert(conn, 'games', {'slug': 'pokemon', 'title': 'Pokémon'})
        insert(conn, 'games', {'slug': 'system', 'title': 'System'})
        add_title(conn, 'POKEMON', 'duplicate')
        conn.execute('''insert into game_title_catalog(name,name_folded,source,external_id,platforms)
            select 'Game '||lpad(i::text,5,'0'), 'game '||lpad(i::text,5,'0'),
                   'igdb',i::text,array['PS5'] from generate_series(1,6000) i''')
    first = user_api.get('/games/title-suggestions?limit=3').json()
    assert first == {'titles': ['Pokémon', 'System', 'Game 00001'], 'total': 6002, 'has_more': True, 'system_total': 2}
    assert user_api.get('/games/title-suggestions?limit=2&offset=1').json()['titles'] == ['System', 'Game 00001']
    assert user_api.get('/games/title-suggestions?limit=2&offset=5500').json()['titles'] == ['Game 05499', 'Game 05500']
    assert user_api.get('/games/title-suggestions?limit=50&offset=6000').json() == {
        'titles': ['Game 05999', 'Game 06000'], 'total': 6002, 'has_more': False, 'system_total': 2}
    assert user_api.get('/games/title-suggestions?limit=51').status_code == 422
    assert user_api.get('/games/title-suggestions?offset=-1').status_code == 422


def test_public_route_empty_catalog_and_auth_unchanged():
    assert Api().get('/games/title-suggestions').status_code == 401
    user_api = login(make_user('catalog_empty'))
    with tx() as conn:
        insert(conn, 'games', {'slug': 'god-of-war', 'title': 'God of War'})
    response = user_api.get('/games/title-suggestions?q=war')
    assert response.status_code == 200
    assert response.json() == {'titles': ['God of War'], 'total': 1, 'has_more': False, 'system_total': 1}


def test_postgres_sync_idempotency_update_and_partial_failure(monkeypatch):
    class Fake:
        source = 'igdb'
        name = 'Pokémon'
        broken = False

        def pages(self):
            yield [{'id': 1, 'name': self.name, 'platforms': ['PS4']}]
            if self.broken:
                raise RuntimeError('do not expose this transport exception')
    fake = Fake()
    first = catalog.sync_catalog(client=fake)
    assert (first['read'], first['inserted'], first['updated'], first['error']) == (1, 1, 0, None)
    second = catalog.sync_catalog(client=fake)
    assert (second['inserted'], second['updated']) == (0, 0)
    fake.name, fake.broken = 'Pokémon II', True
    third = catalog.sync_catalog(client=fake)
    assert (third['inserted'], third['updated'], third['error']) == (0, 1, 'sync_failed')
    with tx() as conn:
        row = one(conn, 'select * from game_title_catalog')
        assert row['name_folded'] == 'pokemon ii'
        assert one(conn, "select count(*) n from audit_logs where action='game.title_catalog_sync'")['n'] == 3


def test_admin_superadmin_mfa_rate_limit_and_audit(monkeypatch):
    path = '/admin/games/title-catalog/sync'
    called = []
    def fake_sync(**kwargs):
        called.append(kwargs)
        return {'source': 'igdb', 'read': 10, 'inserted': 8, 'updated': 2, 'error': None}
    monkeypatch.setattr(catalog, 'sync_catalog', fake_sync)
    assert Api().post(path).status_code == 401
    assert login(make_user('catalog_client')).post(path).status_code == 403
    adm, _ = admin_api('catalog_adm', role='admin')
    assert adm.post(path).status_code == 403
    no_mfa = login(make_user('catalog_nomfa', roles=('client', 'superadmin')))
    assert no_mfa.post(path).status_code == 403
    assert called == []
    sup, user = admin_api('catalog_sup')
    response = sup.post(path)
    assert response.status_code == 200, response.text
    assert response.json()['inserted'] == 8
    assert called == [{'actor_id': str(user['id'])}]
    assert sup.post(path).status_code == 429
    with tx() as conn:
        event = one(conn, "select * from audit_logs where action='game.title_catalog_sync_requested'")
        assert str(event['actor_user_id']) == str(user['id'])
        assert event['details'] == response.json()


def test_status_shows_last_recorded_sync():
    path = '/admin/games/title-catalog/status'
    adm, _ = admin_api('catalog_status', role='admin')
    assert adm.get(path).json() == {'last_sync_at': None, 'complete': None}
    with tx() as conn:
        audit_event(conn, 'game.title_catalog_sync', 'game_title_catalog', details={'error': None})
    body = adm.get(path).json()
    assert body['last_sync_at'] and body['complete'] is True
    assert login(make_user('catalog_status_client')).get(path).status_code == 403


def test_rls_no_public_policies():
    with tx() as conn:
        assert one(conn, "select relrowsecurity enabled from pg_class where oid='game_title_catalog'::regclass")['enabled']
        assert one(conn, "select count(*) n from pg_policies where tablename='game_title_catalog'")['n'] == 0


def test_concurrent_sync_is_rejected_without_network():
    from app.core.db import get_pool
    with get_pool().connection() as conn:
        conn.execute('select pg_advisory_lock(%s)', (catalog.SYNC_LOCK,))
        try:
            result = catalog.sync_catalog()
            assert result['error'] == 'sync_in_progress'
        finally:
            conn.execute('select pg_advisory_unlock(%s)', (catalog.SYNC_LOCK,))


def test_weekly_off_by_default_and_due_check(monkeypatch):
    monkeypatch.delenv('TITLE_CATALOG_WEEKLY_ENABLED', raising=False)
    assert catalog.weekly_sync() == {'skipped': True}
    monkeypatch.setenv('TITLE_CATALOG_WEEKLY_ENABLED', 'true')
    monkeypatch.setenv('TITLE_CATALOG_SOURCE', 'rawg')
    monkeypatch.delenv('RAWG_API_KEY', raising=False)
    # Credencial ausente também conta como tentativa semanal auditada, sem rede.
    assert catalog.weekly_sync()['error'] == 'credentials_missing'
    assert catalog.weekly_sync()['skipped'] is True
