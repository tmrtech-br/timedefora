"""Card 340 fase C: cache de TTL curto das partes editoriais do catálogo. Sem banco."""
import pytest

from app.core import db
from app.services import catalog, settings_store as store


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv('CATALOG_CACHE_TTL_SECONDS', '60')
    catalog.invalidate_catalog_cache()
    yield
    catalog.invalidate_catalog_cache()


def test_default_ttl_and_env_override(monkeypatch):
    monkeypatch.delenv('CATALOG_CACHE_TTL_SECONDS')
    assert catalog.catalog_cache_ttl() == 60.0
    monkeypatch.setenv('CATALOG_CACHE_TTL_SECONDS', 'lixo')
    assert catalog.catalog_cache_ttl() == 60.0
    monkeypatch.setenv('CATALOG_CACHE_TTL_SECONDS', '0')
    assert catalog.catalog_cache_ttl() == 0.0


def test_hit_within_ttl_returns_independent_copy():
    calls = []
    loader = lambda: calls.append(1) or {'a': [1]}
    first = catalog._shared(('k',), loader)
    first['a'].append(2)                      # mutar a resposta não contamina o cache
    assert catalog._shared(('k',), loader) == {'a': [1]}
    assert len(calls) == 1


def test_ttl_zero_disables_cache(monkeypatch):
    monkeypatch.setenv('CATALOG_CACHE_TTL_SECONDS', '0')
    calls = []
    for _ in range(3):
        catalog._shared(('k',), lambda: calls.append(1) or 1)
    assert len(calls) == 3


def test_expires_after_ttl(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(catalog.time, 'monotonic', lambda: clock[0])
    calls = []
    loader = lambda: calls.append(1) or len(calls)
    assert catalog._shared(('k',), loader) == 1
    clock[0] += 59
    assert catalog._shared(('k',), loader) == 1
    clock[0] += 2
    assert catalog._shared(('k',), loader) == 2


def test_invalidation_and_settings_save_drop_cache():
    calls = []
    loader = lambda: calls.append(1) or len(calls)
    catalog._shared(('k',), loader)
    catalog.invalidate_catalog_cache()
    catalog._shared(('k',), loader)
    store.invalidate_settings_snapshots()     # parâmetros salvos (ex.: plataformas desligadas)
    catalog._shared(('k',), loader)
    assert len(calls) == 3


def test_invalidation_during_load_discards_stale_result():
    def loader():
        catalog.invalidate_catalog_cache()    # escrita concluída enquanto lia
        return 'antigo'
    assert catalog._shared(('k',), loader) == 'antigo'
    assert catalog._shared(('k',), lambda: 'novo') == 'novo'


def test_keys_separate_owner_filter_and_disabled_platforms(monkeypatch):
    seen = []
    monkeypatch.setattr(catalog, '_published_games', lambda conn, owner, off: seen.append((owner, tuple(off))) or [{'id': owner}])
    platforms = [['ps4']]
    monkeypatch.setattr(catalog, 'disabled_platforms', lambda conn: platforms[0])
    assert catalog.published_games(None) == [{'id': ''}]
    assert catalog.published_games(None) == [{'id': ''}]
    assert catalog.published_games(None, owner=' ana ') == [{'id': ' ana '}]
    platforms[0] = ['ps4', 'ps5']
    catalog.published_games(None)
    assert seen == [('', ('ps4',)), (' ana ', ('ps4',)), ('', ('ps4', 'ps5'))]


def test_labels_and_popularity_cached_by_arguments(monkeypatch):
    calls = []
    monkeypatch.setattr(catalog, '_labels_by_game', lambda conn, ids: calls.append(('l', tuple(ids))) or {})
    monkeypatch.setattr(catalog, '_popularity', lambda conn, days, metric: calls.append(('p', days, metric)) or {})
    catalog.labels_by_game(None, ['b', 'a']); catalog.labels_by_game(None, ['a', 'b'])
    catalog.popularity(None, 7, 'minutes_played'); catalog.popularity(None, 7, 'minutes_played'); catalog.popularity(None, 30, 'minutes_played')
    assert calls == [('l', ('b', 'a')), ('p', 7, 'minutes_played'), ('p', 30, 'minutes_played')]


def test_helper_writes_to_catalog_tables_invalidate_after_commit(monkeypatch):
    invalidated = []
    monkeypatch.setattr(catalog, 'invalidate_catalog_cache', lambda: invalidated.append(1))
    class Conn:
        def execute(self, *a, **k):
            return type('R', (), {'fetchone': lambda s: {'id': 1}})()
    # fora de transação gerenciada: invalida na hora
    db.insert(Conn(), 'games', {'title': 'x'})
    db.update(Conn(), 'console_game_assignments', 1, {'status': 'active'})
    db.insert(Conn(), 'audit_logs', {'x': 1})   # tabela alheia ao catálogo: nada
    assert len(invalidated) == 2


def test_invalidate_after_commit_waits_for_commit(monkeypatch):
    invalidated, actions = [], []
    monkeypatch.setattr(catalog, 'invalidate_catalog_cache', lambda: invalidated.append(1))
    import app.core.db as dbmod
    monkeypatch.setattr(dbmod, 'after_commit', lambda conn, fn: actions.append(fn))
    catalog.invalidate_after_commit(object())
    assert invalidated == [] and len(actions) == 1
    actions[0]()
    assert invalidated == [1]


def test_owner_case_is_normalized_and_random_owners_cannot_evict_main(monkeypatch):
    loads = []
    monkeypatch.setattr(catalog, '_published_games', lambda conn, owner, off: loads.append(owner) or [{'id': 'x'}])
    monkeypatch.setattr(catalog, 'disabled_platforms', lambda conn: [])
    catalog.published_games(None)                     # lista completa (balde main)
    catalog.published_games(None, owner='Ana'); catalog.published_games(None, owner=' ANA ')
    assert loads == ['', 'Ana']                       # caixa/espacos: mesma entrada
    for i in range(200):                               # cliente varrendo owners aleatorios
        catalog.published_games(None, owner=f'rand{i}')
    assert len([k for k in catalog._shared_cache if k[0] == 'owner']) <= 16
    before = len(loads)
    catalog.published_games(None)                     # a lista completa continua em cache
    assert len(loads) == before
