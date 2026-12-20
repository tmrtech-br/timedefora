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
    def poll(*args):
        cr._worker_state.recovering = next(states)
        return True
    monkeypatch.setattr(cr, 'poll_console_sessions', poll)
    worker.run()
    assert waits == [2.0, 1.0, 2.0]


def test_worker_reuses_outage_query_without_extra_probe(monkeypatch):
    from app.services import console_reconnect as cr
    from contextlib import contextmanager
    queries = []
    class Result:
        def fetchall(self):
            return []
        def fetchone(self):
            return {'active': 1}
    class Conn:
        def execute(self, query, params=None):
            queries.append(query)
            return Result()
    @contextmanager
    def tx():
        yield Conn()
    monkeypatch.setattr(cr, 'tx', tx)
    monkeypatch.setattr(cr, '_apply_completed', lambda: None)
    monkeypatch.setattr(cr, '_pending', {})
    assert cr.poll_console_sessions(datetime(2026, 1, 1)) is True
    assert cr._worker_state.recovering is False
    assert len(queries) == 3
    assert sum(q.startswith('select id from game_sessions') and 'console_down_since is not null' in q for q in queries) == 1
