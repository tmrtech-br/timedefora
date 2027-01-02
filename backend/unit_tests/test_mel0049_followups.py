from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks
from pydantic import ValidationError

from app.routers import admin


@pytest.mark.parametrize('action', ['operational', 'cancel', 'decide'])
def test_admin_full_refund_does_not_start_automatic_partial(monkeypatch, action):
    rid, sid, pid, uid, cid = (uuid4() for _ in range(5))
    reservation = {'id': rid, 'console_id': cid, 'user_id': uid, 'status': 'active', 'code': 'R'}
    session = {'id': sid, 'reservation_id': rid, 'status': 'active', 'uncredited_seconds': 60}
    payment = {'id': pid, 'amount_cents': 18000, 'status': 'approved'}
    calls = []
    conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: {'n': 3000}))
    def one(_conn, sql, args=()):
        if 'from cancellation_requests' in sql:
            return {'id': uuid4(), 'reservation_id': rid, 'user_id': uid, 'reason': 'Motivo válido'}
        if 'from game_sessions' in sql:
            return session
        if 'from reservations' in sql:
            return reservation
        if 'from payments' in sql:
            return payment
        return None
    def end(_conn, _session, reason, *, automatic_multiplayer_refund=True):
        assert reason == 'admin'
        calls.append('partial' if automatic_multiplayer_refund else 'end')
    def refund(_conn, payment_id, amount, *args, **kwargs):
        assert payment_id == pid and amount == 15000
        assert 'partial' not in calls
        calls.append('full')
    monkeypatch.setattr(admin, 'one', one)
    monkeypatch.setattr(admin, 'tx', lambda *args: nullcontext(conn))
    monkeypatch.setattr(admin.recovery, 'lock_reservation', lambda _conn, r: r)
    monkeypatch.setattr(admin.sessions, 'end_session', end)
    monkeypatch.setattr(admin.payments, 'create_refund', refund)
    monkeypatch.setattr(admin.scheduling, 'release_reservation', lambda *args: None)
    monkeypatch.setattr(admin.notifications, 'notify', lambda *args, **kwargs: None)
    monkeypatch.setattr(admin.owner_settlements, 'refresh', lambda *args: None)
    monkeypatch.setattr(admin, 'audit_event', lambda *args, **kwargs: None)
    principal = SimpleNamespace(user_id=uid)
    if action == 'operational':
        admin._resolve_affected(conn, [reservation], 'cancel_and_refund', 'Motivo válido', uid)
    elif action == 'cancel':
        admin.admin_cancel(rid, admin.AdminCancelIn(reason='Motivo válido', refund=True), BackgroundTasks(), principal)
    else:
        admin.decide(uuid4(), admin.DecideIn(approve=True, notes='Motivo válido'), BackgroundTasks(), principal)
    assert calls == ['end', 'full']


def test_admin_cancel_without_refund_keeps_automatic_outage_compensation(monkeypatch):
    rid, uid = uuid4(), uuid4()
    reservation = {'id': rid, 'console_id': uuid4(), 'user_id': uid, 'status': 'active', 'code': 'R'}
    session = {'id': uuid4(), 'reservation_id': rid, 'status': 'active', 'uncredited_seconds': 60}
    conn = SimpleNamespace(execute=lambda *args: None)
    def one(_conn, sql, args=()):
        if 'from reservations' in sql: return reservation
        if 'from game_sessions' in sql: return session
        return None
    monkeypatch.setattr(admin, 'one', one)
    monkeypatch.setattr(admin, 'tx', lambda *args: nullcontext(conn))
    monkeypatch.setattr(admin.recovery, 'lock_reservation', lambda _conn, r: r)
    called = []
    monkeypatch.setattr(admin.sessions, 'end_session', lambda *args, **kw: called.append(kw))
    monkeypatch.setattr(admin.scheduling, 'release_reservation', lambda *args: None)
    monkeypatch.setattr(admin.notifications, 'notify', lambda *args, **kwargs: None)
    monkeypatch.setattr(admin, 'audit_event', lambda *args, **kwargs: None)
    admin.admin_cancel(rid, admin.AdminCancelIn(reason='Motivo válido', refund=False),
                       BackgroundTasks(), SimpleNamespace(user_id=uid))
    assert called == [{'automatic_multiplayer_refund': True}]


def test_negative_admin_refund_is_rejected():
    with pytest.raises(ValidationError):
        admin.DecideIn(approve=True, notes='Motivo válido', refund_cents=-1)


@pytest.mark.parametrize(('amount', 'automatic', 'manual', 'notify'), [
    (0, True, False, False), (1000, False, True, True), (None, False, True, False),
])
def test_decide_zero_and_partial_keep_explicit_policy(monkeypatch, amount, automatic, manual, notify):
    rid, uid, sid, pid = (uuid4() for _ in range(4))
    r = {'id': rid, 'console_id': uuid4(), 'user_id': uid, 'status': 'active', 'code': 'R'}
    session = {'id': sid, 'reservation_id': rid, 'status': 'active', 'uncredited_seconds': 60}
    def one(conn, sql, args=()):
        if 'from cancellation_requests' in sql: return {'reservation_id': rid, 'user_id': uid, 'reason': 'motivo'}
        if 'from reservations' in sql: return r
        if 'from game_sessions' in sql: return session
        if 'from payments' in sql: return {'id': pid, 'amount_cents': 18000}
    conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: {'n': 3000}))
    monkeypatch.setattr(admin, 'tx', lambda *args: nullcontext(conn))
    monkeypatch.setattr(admin, 'one', one)
    calls, refunds, alerts = [], [], []
    monkeypatch.setattr(admin.sessions, 'end_session', lambda *a, **kw: calls.append(kw['automatic_multiplayer_refund']))
    monkeypatch.setattr(admin.payments, 'create_refund', lambda *a, **kw: refunds.append(a[2]))
    monkeypatch.setattr(admin.preparation, 'notify_staff', lambda *a, **kw: alerts.append(True))
    monkeypatch.setattr(admin.owner_settlements, 'refresh', lambda *a: None)
    monkeypatch.setattr(admin.notifications, 'notify', lambda *a, **kw: None)
    admin.decide(uuid4(), admin.DecideIn(approve=True, notes='Motivo válido', refund_cents=amount),
                 BackgroundTasks(), SimpleNamespace(user_id=uid))
    assert calls == [automatic]
    assert bool(refunds) is manual and bool(alerts) is notify
    if refunds: assert refunds == [amount if amount is not None else 15000]


def test_savepoint_discards_only_rolled_back_callbacks():
    from app.core import db
    conn = SimpleNamespace(transaction=nullcontext)
    actions = [lambda: None]
    token = db._commit_actions.set((conn, actions))
    try:
        with pytest.raises(RuntimeError):
            with db.isolated_savepoint(conn):
                db.after_commit(conn, lambda: None)
                raise RuntimeError('falha simulada')
        assert len(actions) == 1
    finally:
        db._commit_actions.reset(token)


def test_worker_failure_isolated_and_next_item_runs(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app import worker
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = [{'id': 'bad', 'reservation_id': 'bad'}, {'id': 'good', 'reservation_id': 'good'}]
    processed, alerts = [], []
    class Conn:
        def transaction(self): return nullcontext()
        def execute(self, sql, args=()):
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: rows if 'from game_sessions where status' in sql else [])
    monkeypatch.setattr(worker, 'lock_session', lambda conn, sid, **kw: {
        'id': sid, 'status': 'active', 'contract_ends_at': now-timedelta(seconds=1),
        'console_down_since': None, 'first_connected_at': now, 'reservation_id': sid})
    monkeypatch.setattr(worker, 'defer_time_up', lambda *args: False)
    def end(conn, s, *args):
        if s['id'] == 'bad': raise RuntimeError('falha simulada')
        processed.append(s['id'])
    monkeypatch.setattr(worker.sessions, 'end_session', end)
    monkeypatch.setattr(worker.preparation, 'notify_staff', lambda *a, **kw: alerts.append(kw['dedupe']))
    assert worker._end_expired_sessions(Conn(), now) == 1
    assert processed == ['good'] and alerts == ['worker-item:sessão:bad']


def test_forced_end_failure_does_not_block_other_sessions(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.services import forced_end, preparation, sessions
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    due = now - timedelta(seconds=1)
    rows = [{'id': 'bad', 'forced_end_at': due}, {'id': 'good', 'forced_end_at': due}]
    class Conn:
        def transaction(self): return nullcontext()
        def execute(self, sql, args=()): return SimpleNamespace(fetchall=lambda: rows)
    monkeypatch.setattr(forced_end, 'lock_session', lambda conn, sid, **kw: {
        'id': sid, 'status': 'active', 'forced_end_at': due, 'first_connected_at': now})
    processed, alerts = [], []
    def end(conn, session, *args):
        if session['id'] == 'bad': raise RuntimeError('falha simulada')
        processed.append(session['id'])
    monkeypatch.setattr(sessions, 'end_session', end)
    monkeypatch.setattr(preparation, 'notify_staff', lambda *a, **kw: alerts.append(kw['dedupe']))
    assert forced_end.end_due(Conn(), now) == 1
    assert processed == ['good'] and alerts == ['worker-item:sessão:bad']
