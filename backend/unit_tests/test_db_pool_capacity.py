"""Pool e HTTP sem DSN remoto, lifespan ou banco real."""
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient
from psycopg_pool import PoolTimeout

from app.config import Settings, settings
from app.core import db
from app.core.db_pool import ObservedConnectionPool
from app import main


def test_defaults_preserve_current_capacity_and_wait(monkeypatch):
    for key in ('DB_POOL_MAX_SIZE', 'DB_HEARTBEAT_POOL_MAX_SIZE', 'DB_POOL_TIMEOUT',
                'DB_HEARTBEAT_POOL_TIMEOUT', 'DB_POOL_HTTP_503', 'DB_POOL_METRICS'):
        monkeypatch.delenv(key, raising=False)
    config = Settings()
    assert (config.db_pool_max_size, config.db_heartbeat_pool_max_size) == (10, 2)
    assert (config.db_pool_timeout, config.db_heartbeat_pool_timeout) == (30, 30)
    assert not config.db_pool_http_503 and not config.db_pool_metrics


@pytest.mark.parametrize('name', ['DB_POOL_TIMEOUT', 'DB_HEARTBEAT_POOL_TIMEOUT'])
@pytest.mark.parametrize('value', ['0', '-1', 'nan', 'inf', 'oops', '', '1e999'])
def test_invalid_timeout_falls_back_with_safe_warning(monkeypatch, caplog, name, value):
    for key in ('DB_POOL_TIMEOUT', 'DB_HEARTBEAT_POOL_TIMEOUT'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(name, value)
    with caplog.at_level(logging.WARNING, logger='app.config'):
        config = Settings()
    assert (config.db_pool_timeout, config.db_heartbeat_pool_timeout) == (30, 30)
    records = [record for record in caplog.records if record.name == 'app.config']
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].getMessage() == f'{name} inválido; usando padrão.'
    assert records[0].args == (name,)
    assert records[0].exc_info is None


@pytest.mark.parametrize('value', ['0.2', '1', '30', ' 2.5 '])
def test_valid_timeouts_do_not_warn(monkeypatch, caplog, value):
    monkeypatch.setenv('DB_POOL_TIMEOUT', value)
    monkeypatch.setenv('DB_HEARTBEAT_POOL_TIMEOUT', value)
    with caplog.at_level(logging.WARNING, logger='app.config'):
        config = Settings()
    assert (config.db_pool_timeout, config.db_heartbeat_pool_timeout) == (float(value), float(value))
    assert not [record for record in caplog.records if record.name == 'app.config']


def test_api_and_worker_import_with_invalid_timeouts():
    environment = os.environ.copy()
    environment.update(DB_POOL_TIMEOUT='sensitive-invalid-timeout', DB_HEARTBEAT_POOL_TIMEOUT='nan')
    result = subprocess.run(
        [sys.executable, '-c',
         'import app.main, app.worker; from app.config import settings; '
         'assert settings.db_pool_timeout == settings.db_heartbeat_pool_timeout == 30'],
        cwd=Path(__file__).resolve().parents[1], env=environment,
        capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=20)
    assert result.returncode == 0
    assert result.stdout == ''
    assert 'DB_POOL_TIMEOUT' in result.stderr and 'DB_HEARTBEAT_POOL_TIMEOUT' in result.stderr
    assert 'sensitive-invalid-timeout' not in result.stderr
    assert 'Traceback' not in result.stderr


def test_independent_limits_propagate_to_all_borrowers(monkeypatch):
    created = []

    class Pool:
        def __init__(self, *args, **kwargs):
            created.append(kwargs)

        def close(self):
            pass

    config = Settings()
    config.db_pool_max_size, config.db_heartbeat_pool_max_size = 6, 1
    config.db_pool_timeout, config.db_heartbeat_pool_timeout = .5, .2
    monkeypatch.setattr(db, 'settings', config)
    monkeypatch.setattr(db, 'ConnectionPool', Pool)
    monkeypatch.setattr(db, '_pool', None)
    monkeypatch.setattr(db, '_heartbeat_pool', None)
    assert db.get_pool() is db.get_pool()
    assert db.get_heartbeat_pool() is db.get_heartbeat_pool()
    assert [(x['max_size'], x['timeout']) for x in created] == [(6, .5), (1, .2)]
    assert all(x['kwargs']['prepare_threshold'] is None for x in created)
    db.close_pool()


def test_real_pool_queue_expires_without_connecting(monkeypatch, caplog):
    monkeypatch.setattr(settings, 'db_pool_metrics', True)
    pool = ObservedConnectionPool('', min_size=0, max_size=1, timeout=.02, open=False)
    # Worker de abertura suprimido: fila real, nenhuma tentativa de conexão/DSN.
    monkeypatch.setattr(pool, '_add_connection', lambda *args, **kwargs: None)
    pool.open()
    try:
        with caplog.at_level(logging.INFO, logger='locaplay.db_pool'):
            for _ in range(2):
                started = time.monotonic()
                with pytest.raises(PoolTimeout):
                    with pool.connection():
                        pytest.fail('Não há conexão disponível')
                assert time.monotonic() - started < 1
        records = [r.message for r in caplog.records if r.name == 'locaplay.db_pool']
        assert len(records) == 1  # limitação de volume
        assert 'timeout=True' in records[0] and 'waiting=' in records[0]
        assert pool.get_stats()['requests_errors'] == 2
    finally:
        pool.close()


@pytest.mark.parametrize('metrics', [True, False])
def test_observed_pool_returns_connection_on_body_failure(monkeypatch, metrics):
    monkeypatch.setattr(settings, 'db_pool_metrics', metrics)
    events = []

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            events.append('rollback' if args[0] else 'commit')

    conn = Conn()
    pool = ObservedConnectionPool('', min_size=0, max_size=1, open=False)
    monkeypatch.setattr(pool, 'getconn', lambda **kwargs: conn)
    monkeypatch.setattr(pool, 'putconn', lambda returned: events.append(returned))
    with pytest.raises(ValueError):
        with pool.connection():
            raise ValueError('synthetic')
    assert events == ['rollback', conn]
    pool.close()


@pytest.mark.asyncio
async def test_lifespan_closes_pool_when_body_fails(monkeypatch):
    events = []
    monkeypatch.setattr(settings, 'run_worker', False)
    monkeypatch.setattr(settings, 'validate', lambda: None)
    monkeypatch.setattr(main, 'get_pool', lambda: None)
    monkeypatch.setattr(main.payments, 'validate_payment_environment', lambda: None)   # sem banco
    monkeypatch.setattr(main, 'close_pool', lambda: events.append('closed'))
    monkeypatch.setattr(main, 'flush_egress_metrics', lambda: events.append('flushed'))
    with pytest.raises(ValueError):
        async with main.lifespan(main.app):
            raise ValueError('synthetic')
    assert events == ['closed', 'flushed']


@pytest.mark.parametrize('heartbeat', [False, True])
def test_tx_returns_connection_and_rolls_back_on_error(monkeypatch, heartbeat):
    events = []

    class Conn:
        def execute(self, *args):
            pass

        @contextmanager
        def transaction(self):
            try:
                yield
            except ValueError:
                events.append('rollback')
                raise

    class Pool:
        @contextmanager
        def connection(self):
            try:
                yield Conn()
            finally:
                events.append('returned')

    monkeypatch.setattr(db, 'get_heartbeat_pool' if heartbeat else 'get_pool', lambda: Pool())
    with pytest.raises(ValueError):
        with db.tx(heartbeat=heartbeat) as conn:
            db.after_commit(conn, lambda: events.append('committed'))
            raise ValueError('synthetic')
    assert events == ['rollback', 'returned']
    assert db._commit_actions.get() is None


@pytest.mark.parametrize('source', ['route', 'maintenance', 'principal'])
@pytest.mark.parametrize('enabled,expected', [(True, 503), (False, 500)])
def test_http_timeout_including_middleware(monkeypatch, source, enabled, expected):
    def exhausted(*args, **kwargs):
        raise PoolTimeout('synthetic-private-dsn')

    monkeypatch.setattr(settings, 'db_pool_http_503', enabled)
    monkeypatch.setattr(main, '_timed_maintenance_status', exhausted if source == 'maintenance' else lambda *a: None)
    monkeypatch.setattr(main, 'load_principal', exhausted if source == 'principal' else lambda *a: None)
    def route_exhausted():
        return exhausted()

    main.app.add_api_route('/_pool_unit/', route_exhausted, methods=['GET'])
    mounted = main.app.routes[-1]
    try:
        client = TestClient(main.app, raise_server_exceptions=False)
        response = client.get('/_pool_unit/', headers={'Origin': settings.cors_origins[0],
                              'Cookie': f'{main.SESSION_COOKIE}=synthetic'})
        assert response.status_code == expected
        if enabled:
            assert response.json()['code'] == 'db_pool_exhausted'
            assert response.headers['retry-after'] == '1'
            assert response.headers['access-control-allow-origin'] == settings.cors_origins[0]
            assert 'synthetic-private' not in response.text
    finally:
        main.app.routes.remove(mounted)
