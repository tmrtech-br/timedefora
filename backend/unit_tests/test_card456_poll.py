import sqlite3
from datetime import datetime, timedelta


def test_poll_due_faster_only_during_recovery():
    from app.services.console_reconnect import _status_cutoffs, _status_due_clause
    now = datetime(2026, 1, 1, 12)
    db = sqlite3.connect(':memory:')
    db.execute('create table sessions (id integer, console_status_checked_at timestamp, console_down_since timestamp)')
    db.executemany('insert into sessions values (?,?,?)', [
        (1, now - timedelta(seconds=1.5), now),
        (2, now - timedelta(seconds=1.5), None),
        (3, now - timedelta(seconds=2), None),
        (4, now - timedelta(seconds=.5), now),
        (5, None, None),
    ])
    for prefix in ('', 's.'):
        clause = _status_due_clause(prefix).replace('%s', '?')
        result = db.execute('select id from sessions s where ' + clause + ' order by id', _status_cutoffs(now)).fetchall()
        assert result == [(1,), (3,), (5,)]


def test_worker_waits_one_second_only_while_recovering(monkeypatch):
    from app.services import console_reconnect as cr
    waits = []
    worker = cr.ConsoleStatusWorker()
    class Wake:
        def clear(self):
            pass
        def wait(self, timeout):
            waits.append(timeout)
            if len(waits) == 3:
                worker._stopping.set()
    states = iter((False, True, False))
    monkeypatch.setattr(cr, '_wake', Wake())
    monkeypatch.setattr(cr, 'use_worker_settings_cache', lambda: None)
    monkeypatch.setattr(cr, 'poll_console_sessions', lambda *args: True)
    monkeypatch.setattr(cr, 'has_recovering_session', lambda: next(states))
    worker.run()
    assert waits == [2.0, 1.0, 2.0]
