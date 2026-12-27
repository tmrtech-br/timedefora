"""Scoped settings reads: invalidation, connection boundaries and uncached writes."""
import asyncio
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.services import settings_store as store


class Connection:
    def __init__(self, values=None):
        self.values = values or {}
        self.calls = 0

    def execute(self, sql, params=None):
        if sql == 'select key, value from global_settings':
            self.calls += 1
            rows = [{'key': k, 'value': deepcopy(v)} for k, v in self.values.items()]
            return SimpleNamespace(fetchall=lambda: rows)
        if 'insert into global_settings' in sql:
            key, value, _ = params
            self.values[key] = deepcopy(value.obj)
            return SimpleNamespace()
        raise AssertionError('unexpected query')


def test_nested_read_blocks_reuse_one_query_and_end_at_outer_boundary():
    conn = Connection({'instagram_handle': 'old'})
    with store.settings_snapshot():
        assert store.get_settings(conn)['instagram_handle'] == 'old'
        with store.settings_snapshot():
            assert store.get_settings(conn)['instagram_handle'] == 'old'
        assert store.get_settings(conn)['instagram_handle'] == 'old'
    assert conn.calls == 1
    conn.values['instagram_handle'] = 'new'
    assert store.get_settings(conn)['instagram_handle'] == 'new'
    assert conn.calls == 2


def test_snapshot_never_reuses_another_connections_transaction_view():
    first, second = Connection({'instagram_handle': 'first'}), Connection({'instagram_handle': 'second'})
    with store.settings_snapshot():
        assert store.get_settings(first)['instagram_handle'] == 'first'
        assert store.get_settings(second)['instagram_handle'] == 'second'
    assert first.calls == second.calls == 1


def test_returned_lists_and_defaults_are_not_shared_with_cache_or_callers():
    conn = Connection({'disabled_platforms': ['PS4']})
    defaults_before = deepcopy(store.DEFAULTS)
    with store.settings_snapshot():
        first = store.get_settings(conn)
        first['disabled_platforms'].append('PS5')
        first['session_end_warnings_seconds'].append(123)
        second = store.get_settings(conn)
        assert second['disabled_platforms'] == ['PS4']
        assert second['session_end_warnings_seconds'] == defaults_before['session_end_warnings_seconds']
    assert store.DEFAULTS == defaults_before


def test_explicit_feature_authorization_bypasses_an_existing_read_snapshot():
    conn = Connection({'signup_enabled': True})
    with store.settings_snapshot():
        assert store.get_settings(conn)['signup_enabled']
        conn.values['signup_enabled'] = False
        with pytest.raises(AppError) as error:
            store.require_enabled(conn, 'signup_enabled', 'disabled')
        assert error.value.code == 'feature_disabled'
    assert conn.calls == 2


def test_invalidation_reloads_active_nested_scope_without_a_global_data_cache():
    conn = Connection({'instagram_handle': 'old'})
    with store.settings_snapshot():
        store.get_settings(conn)
        with store.settings_snapshot():
            conn.values['instagram_handle'] = 'new'
            store.invalidate_settings_snapshots()
            assert store.get_settings(conn)['instagram_handle'] == 'new'
        assert store.get_settings(conn)['instagram_handle'] == 'new'
    assert conn.calls == 2


def test_next_worker_read_tick_and_request_always_reload():
    conn = Connection({'agent_heartbeat_timeout_seconds': 90})
    observed = []
    for timeout in (90, 120):
        conn.values['agent_heartbeat_timeout_seconds'] = timeout
        with store.settings_snapshot():
            observed.append(store.get_settings(conn)['agent_heartbeat_timeout_seconds'])
            assert store.get_settings(conn)['agent_heartbeat_timeout_seconds'] == timeout
    assert observed == [90, 120]
    assert conn.calls == 2
    assert store._snapshot.get() is None


def test_actual_worker_warning_read_sees_change_on_next_tick(monkeypatch):
    from datetime import datetime, timezone
    from app import worker
    class IdleConnection(Connection):
        def execute(self, sql, params=None):
            if 'select s.*, g.title' in sql:
                return SimpleNamespace(fetchall=lambda: [])
            return super().execute(sql, params)
    conn = IdleConnection({'session_end_warnings_seconds': [60]})
    observed = []
    def read(connection):
        assert store._snapshot.get() is None
        current = store.get_settings(connection)
        observed.append(current['session_end_warnings_seconds'])
        return current
    monkeypatch.setattr(worker, 'get_settings', read)
    worker._session_warnings(conn, datetime.now(timezone.utc))
    conn.values['session_end_warnings_seconds'] = [120]
    worker._session_warnings(conn, datetime.now(timezone.utc))
    assert observed == [[60], [120]]
    assert conn.calls == 2


def test_invalidation_during_select_cannot_validate_an_older_result():
    class SavingConnection(Connection):
        def execute(self, sql, params=None):
            result = super().execute(sql, params)
            if self.calls == 1:
                self.values['instagram_handle'] = 'new'
                store.invalidate_settings_snapshots()
            return result
    conn = SavingConnection({'instagram_handle': 'old'})
    with store.settings_snapshot():
        assert store.get_settings(conn)['instagram_handle'] == 'old'
        assert store.get_settings(conn)['instagram_handle'] == 'new'
    assert conn.calls == 2


def test_concurrent_contexts_never_share_read_results():
    async def read(value):
        conn = Connection({'instagram_handle': value})
        with store.settings_snapshot():
            first = store.get_settings(conn)
            await asyncio.sleep(0)
            second = store.get_settings(conn)
            assert first == second
        assert conn.calls == 1
        return first['instagram_handle']
    async def run():
        return await asyncio.gather(read('one'), read('two'))
    assert asyncio.run(run()) == ['one', 'two']


def test_admin_save_is_uncached_and_invalidates_after_success(monkeypatch):
    from app.routers import admin
    from app.services import owner_terms
    conn = Connection({'instagram_handle': 'old'})
    events = []

    @contextmanager
    def transaction():
        yield conn
        events.append('commit')

    monkeypatch.setattr(admin, 'tx', transaction)
    monkeypatch.setattr(owner_terms, 'lock', lambda *a, **k: None)
    monkeypatch.setattr(owner_terms, 'validate_setting', lambda *a, **k: None)
    def audit(*args, **kwargs):
        assert store._snapshot.get() is None
        assert store.get_settings(conn)['instagram_handle'] == 'new'
        events.append('audit')
    monkeypatch.setattr(admin, 'audit_event', audit)
    principal = SimpleNamespace(user_id='synthetic', has=lambda role: False)
    with store.settings_snapshot():
        assert store.get_settings(conn)['instagram_handle'] == 'old'
        assert admin.put_setting('instagram_handle', admin.SettingIn(value='new'), principal) == {'ok': True}
        assert events == ['audit', 'commit']
        assert store.get_settings(conn)['instagram_handle'] == 'new'
    assert conn.calls == 3


def test_admin_failed_save_restores_outer_context_and_does_not_invalidate(monkeypatch):
    from app.routers import admin
    from app.services import owner_terms
    conn = Connection({'instagram_handle': 'old'})
    generation = store._generation
    @contextmanager
    def transaction():
        saved = deepcopy(conn.values)
        try:
            yield conn
        except Exception:
            conn.values = saved
            raise
    monkeypatch.setattr(admin, 'tx', transaction)
    monkeypatch.setattr(owner_terms, 'lock', lambda *a, **k: None)
    monkeypatch.setattr(owner_terms, 'validate_setting', lambda *a, **k: None)
    monkeypatch.setattr(admin, 'audit_event', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('rollback')))
    principal = SimpleNamespace(user_id='synthetic', has=lambda role: False)
    with store.settings_snapshot():
        store.get_settings(conn)
        outer = store._snapshot.get()
        with pytest.raises(RuntimeError, match='rollback'):
            admin.put_setting('instagram_handle', admin.SettingIn(value='new'), principal)
        assert store._snapshot.get() is outer
        assert store.get_settings(conn)['instagram_handle'] == 'old'
    assert store._generation == generation
    assert conn.calls == 1


def test_public_game_detail_reduces_repeated_reads(monkeypatch):
    from app.routers import catalog as routes
    conn = Connection()

    @contextmanager
    def transaction():
        yield conn
    monkeypatch.setattr(routes, 'tx', transaction)
    game = dict(id='game', description='', age_rating='', requirements='', trailer_url='',
                trailer_licensed=True, min_minutes=1, max_minutes=60,
                commercial_license_status='authorized', stream_rights_allowed=False)
    monkeypatch.setattr(routes, 'one', lambda conn, sql, params=None: game if 'select * from games' in sql else None)
    def read(*args, **kwargs):
        store.get_settings(conn)
        return {}
    monkeypatch.setattr(routes.catalog, 'ratings_by_game_owner', read)
    monkeypatch.setattr(routes.game_offerings, 'offer_cache_key', read)
    monkeypatch.setattr(routes.catalog, 'card', read)
    monkeypatch.setattr(routes.scheduling, 'offered_minutes', lambda *a, **k: [])
    monkeypatch.setattr(routes.scheduling, 'availability_summary', read)
    with monkeypatch.context() as baseline:
        baseline.setattr(routes, 'settings_snapshot', nullcontext)
        before = routes._game_detail('synthetic', None, None)
    assert conn.calls == 6
    conn.calls = 0
    after = routes._game_detail('synthetic', None, None)
    assert before == after
    assert conn.calls == 1
