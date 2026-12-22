"""Notificação real do serviço simulado e refresh oficial, com transações sem PostgreSQL."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services import payments, preparation


def test_notification_dispatches_official_preparation_after_commit_and_deduplicates(monkeypatch):
    now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    payment = dict(provider='simulated', user_id='user', reservation_id='reservation', amount_cents=100, method='pix')
    state = {'status': 'pending', 'in_payment_tx': False, 'event_seen': False, 'prepared': False}
    attempts = []
    class Result:
        def __init__(self, row): self.row = row
        def fetchone(self): return self.row
    class PaymentConn:
        def execute(self, sql, args):
            if 'select * from payments' in sql: return Result(payment)
            if 'select status from payments' in sql: return Result({'status': state['status']})
            assert sql.startswith('update webhook_events')
    class PreparationConn:
        def execute(self, sql, args):
            assert "r.status='confirmed'" in sql
            return Result(None if state['prepared'] else {'id': 'reservation'})
    @contextmanager
    def payment_tx():
        state['in_payment_tx'] = True
        try:
            yield PaymentConn()
        finally:
            state['in_payment_tx'] = False
    @contextmanager
    def preparation_tx():
        yield PreparationConn()
    def record(*a, **kw):
        if state['event_seen']: return None
        state['event_seen'] = True
        return {'id': 'event'}
    def approve(*a, **kw):
        state['status'] = 'approved'
        return 'approved'
    def ensure(rid):
        assert not state['in_payment_tx']
        attempts.append(rid)
        state['prepared'] = True
        return 'ready'
    monkeypatch.setattr(payments, 'settings', SimpleNamespace(payment_provider='simulated', is_production=False, env='test'))
    monkeypatch.setattr(payments, 'tx', payment_tx)
    monkeypatch.setattr(payments, 'live_mode_on', lambda conn: False)   # pagamentos reais desligados
    monkeypatch.setattr(payments.maintenance, 'lock', lambda *a, **kw: None)
    monkeypatch.setattr(payments, 'record_webhook', record)
    monkeypatch.setattr(payments, 'apply_status', approve)
    monkeypatch.setattr(payments, 'dispatch_refunds', lambda *a: None)
    monkeypatch.setattr(preparation, 'tx', preparation_tx)
    monkeypatch.setattr(preparation, 'lead', lambda _: timedelta(minutes=5))
    monkeypatch.setattr(preparation.timeutil, 'now', lambda: now)
    monkeypatch.setattr(preparation, 'ensure_now', ensure)
    user = SimpleNamespace(user_id='user')
    assert attempts == []
    assert payments.simulate_provider_notification('payment', 'approved', user) == 'approved'
    assert attempts == ['reservation']
    assert payments.simulate_provider_notification('payment', 'approved', user) == 'approved'
    preparation.refresh_due('reservation')
    assert attempts == ['reservation']
