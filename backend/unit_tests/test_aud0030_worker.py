from contextlib import contextmanager
from datetime import datetime, timezone
import pytest

import app.worker as worker
from app.config import Settings


def test_step_returns_result_on_success():
    out = {}

    def ok_fn(a, b):
        return a + b

    res = worker._step(out, 'soma', ok_fn, 2, 3)
    assert res == 5
    assert 'soma_error' not in out


def test_step_isolates_exception_and_records_error(caplog):
    out = {}

    def boom():
        raise RuntimeError('falha simulada')

    with caplog.at_level('ERROR', logger='locaplay.worker'):
        res = worker._step(out, 'etapa_x', boom)

    assert res is None
    assert out['etapa_x_error'] is True
    assert any('etapa_x' in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize('inventory_failure', [False, True])
def test_tick_continues_after_step_failure(monkeypatch, inventory_failure):
    from app.services import ai_chat, ai_assist
    monkeypatch.setattr(ai_chat, 'purge_expired', lambda conn: 0)
    monkeypatch.setattr(ai_assist, 'auto_reply_pending', lambda: 0)
    active = {'lock': 0, 'transaction': 0}
    @contextmanager
    def fake_lock():
        active['lock'] += 1
        try:
            yield True
        finally:
            active['lock'] -= 1

    class FakeResult:
        def fetchall(self):
            return []

    class FakeConn:
        def execute(self, *args, **kwargs):
            return FakeResult()

    @contextmanager
    def fake_tx(*args, **kwargs):
        active['transaction'] += 1
        try:
            yield FakeConn()
        finally:
            active['transaction'] -= 1

    standby_calls = []

    monkeypatch.setattr(worker.timeutil, 'now', lambda: datetime(2026, 1, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(worker, '_tick_lock', fake_lock)
    monkeypatch.setattr(worker, 'tx', fake_tx)
    monkeypatch.setattr(worker.console_profiles, 'expire_deadlines', lambda conn, n: {'expired': 0, 'failed': 0})

    def fail_holds(conn, expired_consoles=None):
        if expired_consoles is not None:
            expired_consoles.add('console-rolled-back')
        raise RuntimeError('erro em holds')

    monkeypatch.setattr(worker.scheduling, 'expire_stale_holds', fail_holds)
    monkeypatch.setattr(worker, '_resolve_maintenance_reservations', lambda conn, n: None)
    monkeypatch.setattr(worker, '_end_expired_sessions_isolated', lambda n: 1)
    monkeypatch.setattr(worker.sessions, 'dispatch_agent_cleanup', lambda: None)
    monkeypatch.setattr(worker.operational_leases, 'recover_orphans', lambda: None)
    monkeypatch.setattr(worker.operational_leases, 'recover_preparations', lambda: None)
    monkeypatch.setattr(worker.console_power, 'standby_after_cancel', lambda cid: standby_calls.append(cid))
    monkeypatch.setattr(worker, '_prepare_upcoming', lambda n: 2)
    monkeypatch.setattr(worker, '_start_due_sessions', lambda n: 3)
    monkeypatch.setattr(worker.owner_payouts, 'schedule_due', lambda conn, n: 4)
    monkeypatch.setattr(worker.owner_payouts, 'dispatch', lambda conn, n: 5)
    monkeypatch.setattr(worker, '_remind_before_start', lambda conn, n: 6)
    monkeypatch.setattr(worker, '_session_warnings', lambda conn, n: None)
    monkeypatch.setattr(worker, '_console_health', lambda conn, n: None)
    monkeypatch.setattr(worker.notifications, 'process_deliveries', lambda: 7)
    monkeypatch.setattr(worker.streamer_review_notices, 'run', lambda: 0)
    monkeypatch.setattr(worker.streamer_review_auto, 'run', lambda: 0)
    monkeypatch.setattr(worker.streamer_partnership, 'run', lambda: 0)
    monkeypatch.setattr(worker.payout_discounts, 'advance_due', lambda: 0)
    monkeypatch.setattr(worker.payments, 'dispatch_refunds', lambda: 8)
    monkeypatch.setattr(worker.payments, 'reconcile_pending', lambda: 9)
    monkeypatch.setattr(worker.support_attachments, 'purge_expired', lambda n: 10)
    monkeypatch.setattr(worker, 'process_cleanup', lambda: 11)
    monkeypatch.setattr(worker, 'schedule_weekly_sync', lambda: 12)
    refresh_calls = []
    def refresh_inventory():
        assert active == {'lock': 0, 'transaction': 0}
        refresh_calls.append(True)
        if inventory_failure:
            raise RuntimeError('Sony indisponível')
        return 3
    monkeypatch.setattr(worker.psapp_inventory, 'refresh_due', refresh_inventory)

    out = worker.tick()

    assert refresh_calls == [True]
    if inventory_failure:
        assert out['inventory_refresh_error'] is True
    else:
        assert out['inventory_refreshes'] == 3

    assert out['expire_stale_holds_error'] is True
    assert 'holds_expired' not in out
    assert standby_calls == []
    assert out['sessions_ended'] == 1
    assert out['consoles_prepared'] == 2
    assert out['sessions_started'] == 3
    assert out['payouts_scheduled'] == 4
    assert out['payouts_dispatched'] == 5
    assert out['reminders'] == 6
    assert out['emails'] == 7
    assert out['refunds_dispatched'] == 8
    assert out['reconciled'] == 9
    assert out['support_attachments_purged'] == 10
    assert out['account_deletion_cleanup'] == 11
    assert out['title_catalog'] == 12


def test_db_pool_max_size_minimum_is_two(monkeypatch):
    monkeypatch.setenv('DB_POOL_MAX_SIZE', '1')
    assert Settings().db_pool_max_size == 2

    monkeypatch.setenv('DB_POOL_MAX_SIZE', '0')
    assert Settings().db_pool_max_size == 2

    monkeypatch.setenv('DB_POOL_MAX_SIZE', '6')
    assert Settings().db_pool_max_size == 6
