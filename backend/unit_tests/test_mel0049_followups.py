from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks

from app.routers import admin


@pytest.mark.parametrize('action', ['operational', 'cancel', 'decide'])
def test_admin_full_refund_does_not_start_automatic_partial(monkeypatch, action):
    rid, sid, pid, uid, cid = (uuid4() for _ in range(5))
    reservation = {'id': rid, 'console_id': cid, 'user_id': uid, 'status': 'active', 'code': 'R'}
    session = {'id': sid, 'reservation_id': rid, 'status': 'active', 'uncredited_seconds': 60}
    payment = {'id': pid, 'amount_cents': 18000, 'status': 'approved'}
    calls = []
    conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: None))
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
        assert payment_id == pid and amount == 18000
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
