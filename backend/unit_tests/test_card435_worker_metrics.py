"""Card 435 (AUD-029): instrumentação de duração das etapas do worker sem reorganizar fluxo."""
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import Mock

import app.worker as worker


def _stub_worker_tick(monkeypatch, *, order=None):
    from app.services import ai_assist, ai_chat

    def record(name, ret=0):
        def _fn(*args, **kwargs):
            if order is not None:
                order.append(name)
            return ret
        return _fn

    class FakeResult:
        def fetchall(self):
            return []
        def fetchone(self):
            return {'count': 0}

    class FakeConn:
        def execute(self, *args, **kwargs):
            return FakeResult()

    @contextmanager
    def fake_lock():
        yield True

    @contextmanager
    def fake_tx(*args, **kwargs):
        yield FakeConn()

    monkeypatch.setattr(worker.timeutil, 'now', lambda: datetime(2026, 1, 1, tzinfo=timezone.utc))
    monkeypatch.setattr(worker, '_tick_lock', fake_lock)
    monkeypatch.setattr(worker, 'tx', fake_tx)
    monkeypatch.setattr(ai_chat, 'purge_expired', record('ai_chat_purge', 0))
    monkeypatch.setattr(ai_assist, 'auto_reply_pending', record('ai_auto_reply', 0))
    monkeypatch.setattr(worker.console_profiles, 'expire_deadlines',
                        record('profile_deadlines', {'expired': 0, 'failed': 0}))
    monkeypatch.setattr(worker.scheduling, 'expire_stale_holds', record('expire_stale_holds', 0))
    monkeypatch.setattr(worker, '_resolve_maintenance_reservations', record('resolve_maintenance_reservations', None))
    monkeypatch.setattr(worker, '_end_expired_sessions_isolated', record('end_expired_sessions', 0))
    monkeypatch.setattr(worker.sessions, 'dispatch_agent_cleanup', record('dispatch_agent_cleanup', None))
    monkeypatch.setattr(worker.turn, 'refresh_measurement', record('turn_measurement', None))
    monkeypatch.setattr(worker.turn, 'check_budget_alerts', record('turn_budget_alerts', None))
    monkeypatch.setattr(worker.psapp_inventory, 'refresh_due', record('inventory_refresh', 0))
    monkeypatch.setattr(worker.operational_leases, 'recover_orphans', record('orphan_cleanup', True))
    monkeypatch.setattr(worker.operational_leases, 'recover_preparations', record('preparation_cleanup', True))
    monkeypatch.setattr(worker, '_prepare_upcoming', record('prepare_upcoming', 0))
    monkeypatch.setattr(worker, '_start_due_sessions', record('start_due_sessions', 0))
    monkeypatch.setattr(worker.owner_payouts, 'schedule_due', record('payouts_schedule', 0))
    monkeypatch.setattr(worker.owner_payouts, 'dispatch', record('payouts_dispatch', 0))
    monkeypatch.setattr(worker, '_remind_before_start', record('reminders', 0))
    monkeypatch.setattr(worker, '_session_warnings', record('session_warnings', None))
    monkeypatch.setattr(worker, '_console_health', record('console_health', None))
    monkeypatch.setattr(worker.notifications, 'process_deliveries', record('emails', 0))
    monkeypatch.setattr(worker.streamer_review_notices, 'run', record('streamer_review_notices', 0))
    monkeypatch.setattr(worker.streamer_review_auto, 'run', record('streamer_review_auto', 0))
    monkeypatch.setattr(worker.streamer_partnership, 'run', record('streamer_partnership', 0))
    monkeypatch.setattr(worker.payout_discounts, 'advance_due', record('payout_discounts', 0))
    monkeypatch.setattr(worker.payments, 'dispatch_refunds', record('refunds_dispatched', 0))
    monkeypatch.setattr(worker.payments, 'reconcile_pending', record('reconcile_pending', 0))
    monkeypatch.setattr(worker.support_attachments, 'purge_expired', record('support_attachments_purge', 0))
    monkeypatch.setattr(worker, 'process_cleanup', record('account_deletion_cleanup', 0))
    monkeypatch.setattr(worker, 'schedule_weekly_sync', record('title_catalog', 0))


def test_worker_measures_every_step_and_preserves_order(monkeypatch):
    worker.reset_step_metrics()
    order = []
    _stub_worker_tick(monkeypatch, order=order)

    out = worker.tick()

    durations = out['step_durations_ms']
    assert isinstance(out['tick_duration_ms'], float)
    assert out['tick_duration_ms'] >= 0.0
    expected_steps = {
        'profile_deadlines', 'expire_stale_holds', 'resolve_maintenance_reservations',
        'end_expired_sessions', 'dispatch_agent_cleanup', 'turn_measurement',
        'turn_budget_alerts', 'inventory_refresh', 'orphan_cleanup',
        'preparation_cleanup', 'prepare_upcoming', 'start_due_sessions',
        'recompute_queue', 'payouts', 'reminders', 'console_health', 'emails',
        'refunds_dispatched', 'reconcile_pending', 'psn_operations_reconcile',
        'streamer_review_notices', 'streamer_partnership', 'payout_discounts',
        'support_attachments_purge', 'ai_chat_purge', 'ai_auto_reply',
        'account_deletion_cleanup', 'access_records_purge', 'title_catalog',
    }
    assert expected_steps.issubset(durations.keys())
    assert all(isinstance(v, float) and v >= 0.0 for v in durations.values())
    # Ordem das etapas críticas mantida sem reorganização.
    assert order.index('expire_stale_holds') < order.index('end_expired_sessions')
    assert order.index('end_expired_sessions') < order.index('prepare_upcoming')
    assert order.index('prepare_upcoming') < order.index('start_due_sessions')
    assert order.index('start_due_sessions') < order.index('payouts_schedule')
    assert order.index('payouts_schedule') < order.index('reconcile_pending')

    snap = worker.step_metrics_snapshot()
    assert snap['ticks'] == 1
    assert snap['steps']['end_expired_sessions']['count'] == 1
    assert snap['steps']['end_expired_sessions']['errors'] == 0


def test_worker_logs_slow_step_slow_tick_and_periodic_summary(monkeypatch, caplog):
    worker.reset_step_metrics()
    _stub_worker_tick(monkeypatch)

    clock = {'perf': 0.0, 'mono': 1000.0}
    def fake_perf():
        return clock['perf']

    def slow_prepare(n):
        clock['perf'] += 1.25  # 1250ms (> SLOW_STEP_MS)
        return 1

    def slow_refunds():
        clock['perf'] += 0.90  # total > 2000ms (> SLOW_TICK_MS)
        raise RuntimeError('erro simulado em estorno')

    monkeypatch.setattr(worker.time, 'perf_counter', fake_perf)
    monkeypatch.setattr(worker.time, 'monotonic', lambda: clock['mono'])
    monkeypatch.setattr(worker, '_prepare_upcoming', slow_prepare)
    monkeypatch.setattr(worker.payments, 'dispatch_refunds', slow_refunds)
    monkeypatch.setattr(worker, 'SLOW_STEP_MS', 1000.0)
    monkeypatch.setattr(worker, 'SLOW_TICK_MS', 2000.0)
    monkeypatch.setattr(worker, 'METRICS_LOG_INTERVAL_SECONDS', 60.0)
    worker.reset_step_metrics()

    with caplog.at_level('INFO', logger='locaplay.worker'):
        out = worker.tick()
        assert out['step_durations_ms']['prepare_upcoming'] == 1250.0
        assert out['step_durations_ms']['refunds_dispatched'] == 900.0
        assert out['refunds_dispatched_error'] is True
        assert out['tick_duration_ms'] == 2150.0
        snap = worker.step_metrics_snapshot()
        assert snap['steps']['refunds_dispatched']['errors'] == 1
        assert snap['steps']['prepare_upcoming']['max_ms'] == 1250.0

        # Avança janela para disparar o resumo periódico e zerar os contadores da janela.
        clock['mono'] += 61.0
        worker.tick()

    messages = [record.getMessage() for record in caplog.records]
    assert any('event=worker.step_slow step=prepare_upcoming duration_ms=1250.00' in m for m in messages)
    assert any('event=worker.tick_slow total_ms=2150.00' in m for m in messages)
    assert any('event=worker.metrics_summary ticks=2' in m for m in messages)
    assert worker.step_metrics_snapshot()['ticks'] == 0


def test_metrics_summary_is_warning_and_emitted_once_per_interval(monkeypatch, caplog):
    """A API em produção só mostra WARNING ou acima: o resumo precisa desse nível, sem sair a cada ciclo."""
    clock = {'mono': 1000.0}
    monkeypatch.setattr(worker.time, 'monotonic', lambda: clock['mono'])
    worker.reset_step_metrics()

    def run_tick_at(elapsed_seconds):
        clock['mono'] = 1000.0 + elapsed_seconds
        worker._finalize_tick_metrics({'step_durations_ms': {'emails': 10.0}}, worker.time.perf_counter())

    def summaries():
        return [r for r in caplog.records if 'event=worker.metrics_summary' in r.getMessage()]

    interval = worker.METRICS_LOG_INTERVAL_SECONDS
    assert interval == 300.0
    with caplog.at_level('DEBUG', logger='locaplay.worker'):
        run_tick_at(1)
        run_tick_at(interval - 1)
        assert summaries() == []
        run_tick_at(interval)
        assert [r.levelname for r in summaries()] == ['WARNING']
        assert 'ticks=3' in summaries()[0].getMessage()
        run_tick_at(interval + 1)
        run_tick_at(2 * interval - 1)
        assert len(summaries()) == 1
        run_tick_at(2 * interval)
        assert [r.levelname for r in summaries()] == ['WARNING', 'WARNING']
    worker.reset_step_metrics()
