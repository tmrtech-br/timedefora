"""O estágio administrativo de perfil não pode interromper o worker."""
from contextlib import contextmanager
from unittest.mock import Mock
import pytest

from app import worker


@pytest.mark.parametrize('raise_error', [True, False])
@pytest.mark.parametrize('cleanup_error', [True, False])
def test_deadline_failure_keeps_tick_preparation_sessions_and_payments(monkeypatch, raise_error, cleanup_error, caplog):
    from app.services import ai_chat, ai_assist
    monkeypatch.setattr(ai_chat, 'purge_expired', lambda conn: 0)
    monkeypatch.setattr(ai_assist, 'auto_reply_pending', lambda: 0)
    monkeypatch.setattr(worker.psapp_inventory, 'refresh_due', lambda: 0)
    monkeypatch.setattr(worker.streamer_review_notices, 'run', lambda: 0)
    monkeypatch.setattr(worker.streamer_review_auto, 'run', lambda: 0)
    monkeypatch.setattr(worker.streamer_partnership, 'run', lambda: 0)
    monkeypatch.setattr(worker.payout_discounts, 'advance_due', lambda: 0)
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
    # Falha fechada: este teste unitário nunca deve abrir o pool padrão.
    monkeypatch.setattr(worker.operational_leases, 'recover_orphans', Mock(return_value=True))
    monkeypatch.setattr(worker.operational_leases, 'recover_preparations',
                        Mock(side_effect=RuntimeError('token=segredo') if cleanup_error else None))
    monkeypatch.setattr(worker.operational_leases, 'recover_unleased_preparations', Mock(return_value=True))
    def failed(*args):
        if raise_error:
            raise RuntimeError('Falha sintética no levantamento dos prazos')
        return {'expired': 1, 'failed': 2}
    monkeypatch.setattr(worker.console_profiles, 'expire_deadlines', failed)
    for name in ('_resolve_maintenance_reservations', '_end_expired_sessions_isolated', '_remind_before_start',
                 '_session_warnings', '_console_health'):
        monkeypatch.setattr(worker, name, lambda *a: 0)
    monkeypatch.setattr(worker, 'process_cleanup', lambda *a, **kw: 0)
    prepare, start = Mock(return_value=1), Mock(return_value=1)
    monkeypatch.setattr(worker, '_prepare_upcoming', prepare)
    monkeypatch.setattr(worker, '_start_due_sessions', start)
    for target, names in (
        (worker.scheduling, ('expire_stale_holds',)),
        (worker.sessions, ('dispatch_agent_cleanup',)),
        (worker.owner_payouts, ('schedule_due', 'dispatch')),
        (worker.notifications, ('process_deliveries',)),
        (worker.payments, ('dispatch_refunds', 'reconcile_pending')),
        (worker.support_attachments, ('purge_expired',)),
    ):
        for name in names:
            monkeypatch.setattr(target, name, lambda *a, **kw: 0)
    out = worker.tick()
    if raise_error:
        assert out['profile_deadlines_error'] is True
    else:
        assert out['profile_deadlines_expired'] == 1
        assert out['profile_deadlines_failed'] == 2
    assert out['consoles_prepared'] == out['sessions_started'] == 1
    assert out['refunds_dispatched'] == out['reconciled'] == 0
    assert out.get('preparation_cleanup_error', False) is cleanup_error
    worker.operational_leases.recover_unleased_preparations.assert_called_once()
    assert 'segredo' not in caplog.text
    prepare.assert_called_once()
    start.assert_called_once()
