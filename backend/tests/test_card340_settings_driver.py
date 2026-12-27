"""Snapshots and admin saves on the disposable PostgreSQL guarded by conftest."""
from contextlib import nullcontext

from app.core.db import get_pool
from app.routers import catalog as routes
from app.services import catalog, scheduling, settings_store as store
from conftest import admin_api


def test_admin_committed_save_invalidates_active_reader_on_other_connection():
    api, _ = admin_api()
    with get_pool().connection() as reader, store.settings_snapshot():
        assert store.get_settings(reader)['instagram_handle'] == store.DEFAULTS['instagram_handle']
        response = api.put('/admin/settings/instagram_handle', json={'value': 'card340_fresh'})
        assert response.status_code == 200, response.text
        assert store.get_settings(reader)['instagram_handle'] == 'card340_fresh'
    assert api.get('/admin/settings').json()['values']['instagram_handle'] == 'card340_fresh'


def test_invalid_admin_save_keeps_reader_value_and_generation():
    api, _ = admin_api()
    with get_pool().connection() as reader, store.settings_snapshot():
        before = store.get_settings(reader)
        generation = store._generation
        response = api.put('/admin/settings/prep_lead_minutes', json={'value': 0})
        assert response.status_code == 422
        assert store._generation == generation
        assert store.get_settings(reader) == before


def test_real_game_detail_same_payload_with_fewer_settings_queries(world, monkeypatch, record_property):
    read_settings = store._read_settings
    snapshots = routes.settings_snapshot
    calls = []
    def counted(conn):
        calls.append(1)
        return read_settings(conn)
    monkeypatch.setattr(store, '_read_settings', counted)
    measured = []
    outputs = []
    for enabled in (False, True):
        monkeypatch.setattr(routes, 'settings_snapshot', snapshots if enabled else nullcontext)
        catalog.clear_card_cache()
        scheduling.clear_availability_cache()
        calls.clear()
        outputs.append(routes._game_detail(world['game']['slug'], None, None))
        measured.append(len(calls))
    assert outputs[0] == outputs[1]
    assert measured[0] > measured[1] == 1
    record_property('settings_queries_before', measured[0])
    record_property('settings_queries_after', measured[1])
