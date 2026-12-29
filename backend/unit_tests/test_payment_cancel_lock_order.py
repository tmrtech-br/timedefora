"""CT-CONC-004: simula o cancelamento já com a reserva bloqueada."""
from pathlib import Path
from types import SimpleNamespace
import sys

from psycopg.errors import DeadlockDetected

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services import payments


def test_approval_waits_for_cancellation_before_locking_payment(monkeypatch):
    payment = dict(id='payment', reservation_id='reservation', user_id='user',
                   amount_cents=100, status='pending')
    reservation = dict(id='reservation', status='pending_payment')
    payment_locked = False

    def execute(sql, args):
        nonlocal payment_locked
        if 'for update' in sql and ('from reservations' in sql or 'join reservations' in sql):
            if 'join reservations' in sql:
                assert 'for update of r' in sql
            if reservation['status'] == 'pending_payment':
                if payment_locked:
                    raise DeadlockDetected('O cancelamento tem a reserva e precisa do pagamento.')
                # A confirmação espera pela reserva enquanto o cancelamento altera o pagamento.
                reservation['status'] = payment['status'] = 'cancelled'
            row = reservation
        elif sql == 'select * from payments where id=%s for update':
            payment_locked = True
            row = payment.copy()
        elif sql.startswith('update payments set status='):
            payment['status'] = args[0]
            row = None
        elif sql.startswith('select r.*, g.title'):
            row = reservation
        elif sql.startswith('select 1 from payments'):
            row = None
        elif sql == 'select multiplayer_resolution_required from reservations where id=%s':
            assert args == (reservation['id'],)
            row = {'multiplayer_resolution_required': False}
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchone=lambda: row)

    conn = SimpleNamespace(execute=execute)
    events = []
    refunds = []

    def confirm(conn, reservation_id, source, approved_at):
        assert reservation_id == reservation['id']
        assert reservation['status'] == 'cancelled'
        return 'needs_resolution'

    monkeypatch.setattr(payments.maintenance, 'lock', lambda *a, **kw: None)
    monkeypatch.setattr(payments, 'live_mode_on', lambda conn: False)   # pagamentos reais desligados
    monkeypatch.setattr(payments, 'insert', lambda conn, table, event: events.append(event))
    monkeypatch.setattr(payments.scheduling, 'confirm_reservation', confirm)
    monkeypatch.setattr(payments, '_request_refund', lambda conn, pid, amount, *args: refunds.append((pid, amount)))

    assert payments.apply_status(conn, 'payment', 'approved', 'webhook') == 'approved'
    assert [(event['from_status'], event['to_status']) for event in events] == [('cancelled', 'approved')]
    assert refunds == [('payment', 100)]
