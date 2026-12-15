"""Real driver contracts on the disposable local database guarded by conftest."""
import psycopg
import pytest

from app.core.db import get_pool
from app.core import db_egress as metrics


@pytest.fixture
def capture(monkeypatch):
    monkeypatch.setattr(metrics.settings, 'db_egress_metrics', True)
    monkeypatch.setattr(metrics, '_buckets', {})
    monkeypatch.setattr(metrics, '_window_started', metrics.time.monotonic())
    monkeypatch.setattr(metrics, 'WINDOW_SECONDS', 10_000)

    def totals():
        counts = metrics.Counters()
        for counter in metrics._buckets.values():
            counts.add(counter)
        return counts
    return totals


def test_real_parameterized_result_and_transaction_are_preserved(capture):
    with metrics.operation('worker.synthetic'):
        with get_pool().connection() as conn, conn.transaction():
            cursor = conn.execute('select %s::text as value, null::text as absent', ('á',))
            row = cursor.fetchone()
            assert row == {'value': 'á', 'absent': None}
            assert cursor.fetchone() is None
    counts = capture()
    assert counts.calls == 1
    assert counts.rows_received == 1
    assert counts.payload_bytes_sampled == 2
    assert counts.payload_bytes_estimate == 2
    assert counts.transactions_started == 1
    assert counts.transaction_commands == 2
    assert counts.command_cycles == 3
    assert counts.measurement_errors == 0


def test_real_rollback_savepoint_and_original_database_error(capture):
    with metrics.operation('worker.synthetic'):
        with get_pool().connection() as conn, conn.transaction():
            assert conn.execute('select 1 as value').fetchone()['value'] == 1
            with pytest.raises(psycopg.errors.DivisionByZero):
                with conn.transaction():
                    conn.execute('select 1 / 0')
            assert conn.execute('select 2 as value').fetchone()['value'] == 2
    counts = capture()
    assert counts.calls == 3
    assert counts.errors == 1
    assert counts.rows_received == 2
    assert counts.transactions_started == 1
    assert counts.transaction_commands >= 5
    assert counts.measurement_errors == 0


def test_real_executemany_returning_counts_sets_without_consuming_them(capture):
    with metrics.operation('worker.synthetic'):
        with get_pool().connection() as conn:
            cursor = conn.cursor()
            assert cursor.executemany('select %s::text as value', [('a',), ('bb',)], returning=True) is None
            assert cursor.fetchone() == {'value': 'a'}
            assert cursor.nextset()
            assert cursor.fetchone() == {'value': 'bb'}
            assert cursor.nextset() is None
    counts = capture()
    assert counts.calls == 2
    assert counts.rows_received == 2
    assert counts.payload_bytes_sampled == 3
    assert counts.measurement_errors == 0
