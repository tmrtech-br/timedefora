from datetime import datetime, timezone

from app.services import preparation
from app.services import recovery
from app.gamebridge.contract import AdapterError


def test_receipt_block_without_stuck_session_alerts_staff(monkeypatch):
    class Result:
        def __init__(self, value):
            self.value = value

        def fetchone(self):
            return self.value

    class Connection:
        def __init__(self):
            self.queries = []

        def execute(self, sql, args):
            self.queries.append((sql, args))
            if 'select id from game_sessions' in sql:
                return Result(None)
            if 'select code from consoles' in sql:
                return Result({'code': 'PS-TEST'})
            return Result(None)

    notices = []
    monkeypatch.setattr(preparation, 'notify_staff', lambda *a, **kw: notices.append((a, kw)))
    conn = Connection()
    preparation._record_cleanup_blocked(conn, {'console_id': 'console', 'code': 'RES'},
                                        {'id': 'preparation', 'status': 'pending'},
                                        datetime.now(timezone.utc), receipt_block=True)
    assert any('update console_preparations' in sql for sql, _ in conn.queries)
    assert len(notices) == 1
    assert notices[0][1]['dedupe'] == 'cleanup_blocked:preparation:preparation'


def test_options_keep_refund_but_hide_slots_while_cleanup_is_pending(monkeypatch):
    monkeypatch.setattr(recovery, 'eligibility', lambda *a: {'minutes': 10, 'refund_cents': 500, 'payment_id': None})
    monkeypatch.setattr(recovery, 'preparation_cleanup_pending', lambda *a: True)
    def no_slots(*args):
        raise AssertionError('Não consultar vagas que não podem ser oferecidas')
    monkeypatch.setattr(recovery.scheduling, 'recovery_queue_slots', no_slots)
    result = recovery.options(None, {'game_id': 'game'})
    assert result['refund_cents'] == 500
    assert result['suggestions'] == [] and result['same_game'] is None
    assert result['preparation_cleanup_pending'] is True


def test_agent_rejection_alert_identifies_verified_blocking_reservation(monkeypatch):
    from unittest.mock import Mock
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {'code': 'OLD', 'id': 'old-prep', 'console_code': 'PS-1'}
    alert = Mock()
    monkeypatch.setattr(preparation, '_alert_cleanup_blocked', alert)
    error = AdapterError('preparation_cleanup_pending', 'limpeza pendente')
    error.blocking_reservation_id = 'old-reservation'
    preparation._record_agent_preparation_blocked(conn, {'console_id': 'console', 'code': 'NEW'},
                                               {'id': 'new-prep'}, error)
    assert conn.execute.call_args.args[1] == ('old-reservation', 'new-prep', 'console')
    assert 'physical_console_ids' in conn.execute.call_args.args[0]
    assert alert.call_args.args[1:3] == ('preparation:old-prep', 'PS-1')
    assert 'OLD' in alert.call_args.args[3] and 'NEW' in alert.call_args.args[3]
