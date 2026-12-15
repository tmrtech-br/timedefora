"""Offline tests: no database, network, application startup or production fixtures."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import importlib.util
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import psycopg
import pytest

from app.core import db_egress as metrics


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(metrics.settings, 'db_egress_metrics', True)
    monkeypatch.setattr(metrics, '_buckets', {})
    monkeypatch.setattr(metrics, '_window_started', metrics.time.monotonic())
    monkeypatch.setattr(metrics, 'WINDOW_SECONDS', 10_000)
    monkeypatch.setattr(metrics, '_failure_logged', False)


class Result:
    def __init__(self, rows, affected=None):
        self.rows = rows
        self.ntuples = len(rows)
        self.nfields = len(rows[0]) if rows else 0
        self.command_tuples = affected
        self.command_status = b'SELECT'
        self.accesses = 0

    def fname(self, column):
        return b'column'

    def get_value(self, row, column):
        self.accesses += 1
        return self.rows[row][column]


def totals():
    counts = metrics.Counters()
    for value in metrics._buckets.values():
        counts.add(value)
    return counts


def test_counts_all_received_rows_without_consuming_row_factory_or_retaining_values():
    result = Result([[b'SECRET', None], [b'abc', b'123']])
    with metrics.operation('worker.test'):
        metrics._observe_results([result], site='fixed')
    counted = totals()
    assert (counted.calls, counted.rows_received, counted.payload_bytes_sampled) == (1, 2, 12)
    assert counted.payload_bytes_estimate == 12
    assert counted.scopes == 1
    assert 'SECRET' not in repr(metrics._buckets)


def test_sampling_cost_is_bounded_and_estimate_is_labelled():
    result = Result([[b'abc'] * 100 for _ in range(100)])
    counts = metrics._result_counts([result])
    assert result.accesses == metrics.SAMPLE_ROWS * metrics.SAMPLE_COLUMNS
    assert counts.payload_bytes_sampled == 96
    assert counts.payload_bytes_estimate == 30_000
    assert counts.rows_received == 100
    assert counts.returned_cells == 10_000


def test_empty_results_and_affected_rows_do_not_become_returned_rows():
    with metrics.operation('worker.idle'):
        metrics._observe_results([Result([]), Result([], affected=10)], site='fixed')
    assert totals().rows_received == 0
    assert totals().rows_affected == 10
    assert totals().command_cycles == 1


def test_failure_of_measurement_does_not_replace_business_result():
    class BadResult:
        @property
        def ntuples(self):
            raise RuntimeError('secret driver error')
    metrics._observe_results([BadResult()], site='fixed')
    assert totals().measurement_errors == 1
    assert totals().calls == 1
    assert 'secret' not in repr(metrics._buckets)


def test_scopes_isolate_concurrent_requests_and_propagate_to_threadpool():
    async def request(name, count):
        with metrics.operation(name):
            await asyncio.sleep(0)
            context = copy_context()
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(context.run, metrics._record, metrics.Counters(calls=count), 'fixed').result()
    async def run():
        await asyncio.gather(request('http.GET /a/{id}', 2), request('http.GET /b/{id}', 5))
    asyncio.run(run())
    assert metrics._buckets[('http.GET /a/{id}', 'fixed')].calls == 2
    assert metrics._buckets[('http.GET /b/{id}', 'fixed')].calls == 5
    assert metrics._current.get() is None


def test_cardinality_overflow_keeps_counts():
    for n in range(1000):
        with metrics.operation(f'op.{n}'):
            metrics._record(metrics.Counters(calls=1), 'fixed')
    assert len(metrics._buckets) <= metrics.MAX_BUCKETS + 1
    assert totals().calls == 1000
    assert totals().scopes == 1000


def test_disabled_does_not_read_results_publish_or_set_context(monkeypatch):
    monkeypatch.setattr(metrics.settings, 'db_egress_metrics', False)
    @metrics.observed('worker.disabled')
    def routine():
        assert metrics._current.get() is None
        return 42
    assert routine() == 42
    assert metrics._buckets == {}


def test_exception_restores_context_and_still_publishes_scope():
    with pytest.raises(ValueError, match='original'):
        with metrics.operation('worker.failed'):
            raise ValueError('original')
    assert totals().scopes == 1
    assert metrics._current.get() is None


def test_http_sync_endpoint_template_exceptions_and_unmatched_never_log_request_values():
    app = FastAPI()
    app.add_middleware(metrics.EgressMiddleware)

    @app.get('/objects/{id}')
    def handler(id: str):
        metrics._observe_results([Result([[b'private']])], site='fixed')
        return {'id': id}

    @app.get('/failed/{id}')
    def fail(id: str):
        metrics._record(metrics.Counters(calls=1), 'fixed')
        raise RuntimeError('private')

    client = TestClient(app, raise_server_exceptions=False)
    assert client.get('/objects/personal?token=SECRET').json() == {'id': 'personal'}
    assert client.get('/failed/personal').status_code == 500
    assert client.get('/missing/personal?token=SECRET').status_code == 404
    assert ('http.GET /objects/{id}', 'fixed') in metrics._buckets
    assert ('http.GET /failed/{id}', 'fixed') in metrics._buckets
    assert ('http.<unmatched>', '<scope>') in metrics._buckets
    assert 'personal' not in repr(metrics._buckets)
    assert 'SECRET' not in repr(metrics._buckets)


def test_window_emits_aggregate_only_and_survives_logging_failure(monkeypatch, caplog):
    monkeypatch.setattr(metrics, 'WINDOW_SECONDS', 0)
    with caplog.at_level('INFO', logger='locaplay.db_egress'):
        with metrics.operation('worker.test'):
            metrics._observe_results([Result([[b'SECRET']])], site='fixed')
    records = [json.loads(record.getMessage().split('db_egress ', 1)[1]) for record in caplog.records]
    assert sum(record['calls'] for record in records) == 1
    assert sum(record['scopes'] for record in records) == 1
    assert 'SECRET' not in caplog.text
    monkeypatch.setattr(metrics.log, 'info', lambda *args: (_ for _ in ()).throw(RuntimeError('logger')))
    with metrics.operation('worker.test'):
        metrics._observe_results([], site='fixed')


def test_transaction_generator_preserves_result_and_counts_control(monkeypatch):
    def original(self, command, result_format):
        yield 'io'
        return 'unchanged'
    monkeypatch.setattr(psycopg.Connection, '_exec_command', original)
    connection = object.__new__(metrics.EgressConnection)
    with metrics.operation('worker.test'):
        generator = connection._exec_command(b'BEGIN')
        assert next(generator) == 'io'
        with pytest.raises(StopIteration) as stopped:
            next(generator)
        assert stopped.value.value == 'unchanged'
    assert totals().transactions_started == 1
    assert totals().transaction_commands == 1
    assert totals().command_cycles == 1
    assert totals().calls == 0


def test_cursor_preserves_results_and_original_error(monkeypatch):
    cursor = object.__new__(metrics.EgressCursor)
    returned = Result([[b'abc']])

    def execute(self, query, params, **kwargs):
        self._results = [returned]
        return self
    monkeypatch.setattr(psycopg.Cursor, 'execute', execute)
    with metrics.operation('worker.test'):
        assert cursor.execute('do not log SECRET', ('SECRET',)) is cursor
    assert totals().payload_bytes_estimate == 3

    def fail(*args, **kwargs):
        raise psycopg.OperationalError('SECRET')
    monkeypatch.setattr(psycopg.Cursor, 'execute', fail)
    with pytest.raises(psycopg.OperationalError, match='SECRET'):
        cursor.execute('SECRET', ('SECRET',))
    assert totals().errors == 1
    assert 'SECRET' not in repr(metrics._buckets)


@pytest.mark.parametrize('broken', ['_site', '_results', 'rowcount', '_observe_results'])
@pytest.mark.parametrize('batch', [False, True])
def test_private_api_or_accounting_failure_never_changes_success(monkeypatch, caplog, broken, batch):
    class FragileCursor(metrics.EgressCursor):
        def __getattribute__(self, name):
            if name == broken:
                raise RuntimeError('SECRET private API changed')
            return super().__getattribute__(name)

    cursor = object.__new__(FragileCursor)
    def execute(self, *args, **kwargs):
        self._results = [Result([[b'abc']])]
        self._rowcount = 1
        return 'original-success'
    monkeypatch.setattr(psycopg.Cursor, 'execute', execute)
    monkeypatch.setattr(psycopg.Cursor, 'executemany', execute)
    if broken in ('_site', '_observe_results'):
        monkeypatch.setattr(metrics, broken, lambda *a, **k: (_ for _ in ()).throw(RuntimeError('SECRET')))
    with caplog.at_level('WARNING', logger='locaplay.db_egress'):
        for _ in range(3):
            assert (cursor.executemany('SECRET', [(1,)]) if batch else cursor.execute('SECRET')) == 'original-success'
    assert len([r for r in caplog.records if r.name == 'locaplay.db_egress']) <= 1
    assert 'SECRET' not in caplog.text


def test_accounting_failure_never_replaces_original_driver_exception(monkeypatch):
    cursor = object.__new__(metrics.EgressCursor)
    original = psycopg.OperationalError('original')
    monkeypatch.setattr(psycopg.Cursor, 'execute', lambda *a, **k: (_ for _ in ()).throw(original))
    monkeypatch.setattr(metrics, '_observe_results', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('telemetry')))
    with pytest.raises(psycopg.OperationalError) as caught:
        cursor.execute('SECRET')
    assert caught.value is original


def test_disabled_cursor_never_accesses_accounting_or_private_state(monkeypatch):
    monkeypatch.setattr(metrics.settings, 'db_egress_metrics', False)
    monkeypatch.setattr(metrics, '_site', lambda: (_ for _ in ()).throw(AssertionError('site touched')))
    class FragileCursor(metrics.EgressCursor):
        def __getattribute__(self, name):
            if name in ('_results', 'rowcount'):
                raise AssertionError('private state touched')
            return super().__getattribute__(name)
    cursor = object.__new__(FragileCursor)
    monkeypatch.setattr(psycopg.Cursor, 'execute', lambda *a, **k: 'execute-original')
    monkeypatch.setattr(psycopg.Cursor, 'executemany', lambda *a, **k: 'batch-original')
    assert cursor.execute('SECRET') == 'execute-original'
    assert cursor.executemany('SECRET', [(1,)]) == 'batch-original'
    assert metrics._buckets == {}


def test_executemany_consumes_generator_once_and_counts_affected_rows(monkeypatch):
    cursor = object.__new__(metrics.EgressCursor)
    seen = []

    def original(self, query, parameters, *, returning):
        seen.extend(parameters)
        self._results = []
        self._rowcount = len(seen)
        return None

    monkeypatch.setattr(psycopg.Cursor, 'executemany', original)
    with metrics.operation('worker.batch'):
        assert cursor.executemany('SECRET', ((i,) for i in range(3))) is None
    assert seen == [(0,), (1,), (2,)]
    assert totals().calls == 3
    assert totals().rows_affected == 3
    assert totals().command_cycles == 1


def test_nested_scopes_and_late_background_are_not_double_counted():
    with metrics.operation('http.GET /outer') as outer:
        metrics._record(metrics.Counters(calls=1), 'fixed')
        with metrics.operation('worker.inner'):
            metrics._record(metrics.Counters(calls=2), 'fixed')
        metrics._record(metrics.Counters(calls=3), 'fixed')
    outer.add('fixed', metrics.Counters(calls=5))
    assert metrics._buckets[('http.GET /outer', 'fixed')].calls == 4
    assert metrics._buckets[('worker.inner', 'fixed')].calls == 2
    assert metrics._buckets[('background.unscoped', 'fixed')].calls == 5


def test_framing_estimate_includes_empty_responses():
    empty = Result([])
    counts = metrics._result_counts([empty])
    assert counts.payload_bytes_estimate == 0
    assert counts.result_protocol_bytes_estimate == 6 + len(b'SELECT')


def test_both_application_pools_use_instrumented_connection_and_cursor(monkeypatch):
    from app.core import db
    pools = []

    def pool(*args, **kwargs):
        instance = type('FakePool', (), {'close': lambda self: None})()
        pools.append(kwargs)
        return instance

    monkeypatch.setattr(db, '_pool', None)
    monkeypatch.setattr(db, '_heartbeat_pool', None)
    monkeypatch.setattr(db, 'ConnectionPool', pool)
    db.get_pool()
    db.get_heartbeat_pool()
    assert len(pools) == 2
    for config in pools:
        assert config['connection_class'] is metrics.EgressConnection
        assert config['kwargs']['cursor_factory'] is metrics.EgressCursor
        assert config['kwargs']['autocommit'] is True
        assert config['kwargs']['prepare_threshold'] is None


def test_offline_baseline_deduplicates_logs_and_preserves_unknown_wire_bytes(tmp_path):
    path = Path(__file__).resolve().parents[2] / 'scripts' / 'egress_baseline.py'
    spec = importlib.util.spec_from_file_location('baseline', path)
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    record = dict(schema=1, process=1, emitted_at='fixed', window=1,
                  operation='worker.test', query_site='fixed', **vars(metrics.Counters(calls=5, scopes=1)))
    log = tmp_path / 'sample.log'
    log.write_text(('prefix db_egress ' + json.dumps(record) + '\n') * 2 + 'db_egress {invalid\n', encoding='utf-8')
    summary = baseline.summarize([log])
    assert summary['totals']['calls'] == 5
    assert summary['discarded_records'] == 1
    assert summary['operations'][0]['calls_per_scope'] == 5
    assert summary['wire_bytes_received'] is None
    reconciliation = baseline.reconcile(summary, 1, 2, 5)
    assert reconciliation['unexplained_delta_bytes'] == 1_000_000_000
    assert reconciliation['projected_30_day_gb'] == 6
    with pytest.raises(ValueError):
        baseline.reconcile(summary, 2, 1, 5)
