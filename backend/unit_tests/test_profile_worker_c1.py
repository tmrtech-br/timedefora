"""O estágio administrativo de perfil não pode interromper o worker."""
from contextlib import contextmanager
from unittest.mock import Mock

from app import worker


def test_deadline_failure_keeps_tick_preparation_sessions_and_payments(monkeypatch):
    connection = Mock()
    connection.execute.return_value.fetchall.return_value = []
    @contextmanager
    def transaction():
        yield connection
    @contextmanager
    def tick_lock():
        yield True
    monkeypatch.setattr(worker, 'tx', transaction)
    monkeypatch.setattr(worker, '_tick_lock', tick_lock)
    def failed(*args):
        raise RuntimeError('Falha sintética no levantamento dos prazos')
    monkeypatch.setattr(worker.console_profiles, 'expire_deadlines', failed)
    for name in ('_resolve_maintenance_reservations', '_end_expired_sessions', '_remind_before_start',
                 '_session_warnings', '_console_health'):
        monkeypatch.setattr(worker, name, lambda *a: 0)
    prepare, start = Mock(return_value=1), Mock(return_value=1)
    monkeypatch.setattr(worker, '_prepare_upcoming', prepare)
    monkeypatch.setattr(worker, '_start_due_sessions', start)
    for target, names in (
        (worker.scheduling, ('expire_stale_holds',)),
        (worker.sessions, ('dispatch_agent_cleanup',)),
        (worker.owner_payouts, ('schedule_due', 'dispatch')),
        (worker.notifications, ('process_deliveries',)),
        (worker.payments, ('dispatch_refunds', 'reconcile_pending')),
    ):
        for name in names:
            monkeypatch.setattr(target, name, lambda *a, **kw: 0)
    out = worker.tick()
    assert out['profile_deadlines_error'] is True
    assert out['consoles_prepared'] == out['sessions_started'] == 1
    assert out['refunds_dispatched'] == out['reconciled'] == 0
    prepare.assert_called_once()
    start.assert_called_once()
