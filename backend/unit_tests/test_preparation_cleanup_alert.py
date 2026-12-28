from datetime import datetime, timezone

from app.services import preparation
from app.services import recovery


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
    monkeypatch.setattr(recovery, 'eligibility', lambda *a: {'minutes': 10, 'refund_cents': 500})
    monkeypatch.setattr(recovery, 'preparation_cleanup_pending', lambda *a: True)
    def no_slots(*args):
        raise AssertionError('Não consultar vagas que não podem ser oferecidas')
    monkeypatch.setattr(recovery.scheduling, 'recovery_queue_slots', no_slots)
    result = recovery.options(None, {'game_id': 'game'})
    assert result['refund_cents'] == 500
    assert result['suggestions'] == [] and result['same_game'] is None
    assert result['preparation_cleanup_pending'] is True
