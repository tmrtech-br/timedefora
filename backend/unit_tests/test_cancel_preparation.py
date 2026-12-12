from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import sys

from fastapi import BackgroundTasks

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.routers import admin
from app.services import console_power


def test_admin_cancel_queues_scoped_preparation_cleanup_after_commit(monkeypatch):
    r = dict(id='reservation', console_id='console', user_id='user', status='confirmed', code='R')
    committed = []
    @contextmanager
    def tx():
        yield object()
        committed.append(True)
    monkeypatch.setattr(admin, 'tx', tx)
    monkeypatch.setattr(admin, 'one', lambda conn, sql, args: r if 'from reservations' in sql else None)
    monkeypatch.setattr(admin.recovery, 'lock_reservation', lambda conn, hint: hint)
    monkeypatch.setattr(admin.scheduling, 'release_reservation', lambda *a: None)
    monkeypatch.setattr(admin.notifications, 'notify', lambda *a, **kw: None)
    monkeypatch.setattr(admin, 'audit_event', lambda *a, **kw: None)
    background = BackgroundTasks()
    admin.admin_cancel('reservation', SimpleNamespace(reason='cancelado', refund=False),
                       background, SimpleNamespace(user_id='admin'))
    assert committed == [True]
    assert len(background.tasks) == 1
    task = background.tasks[0]
    assert task.func is console_power.standby_after_cancel
    assert task.args == ('console', 'reservation')
