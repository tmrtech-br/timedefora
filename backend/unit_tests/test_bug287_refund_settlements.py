"""BUG-287: estornos acumulados e liquidação nunca usam o repasse antigo."""
from types import SimpleNamespace

import pytest

from app.services import owner_payouts, owner_settlements, payments


@pytest.mark.parametrize('refunds,share,approved,expected,status', [
    ([], 10000, None, 2000, 'eligible'),
    ([300, 700], 10000, None, 1000, 'eligible'),
    ([300, 700], 5000, None, 500, 'eligible'),
    ([300, 1700], 10000, None, 0, 'cancelled'),
    ([2500], 10000, None, 0, 'cancelled'),
    ([1000], 10000, 1500, 1000, 'eligible'),
    ([1000], 10000, 400, 400, 'eligible'),
    ([1], 3333, None, 666, 'eligible'),
])
def test_refresh_net_completed_refunds(monkeypatch, refunds, share, approved, expected, status):
    writes, audits, reconciled = [], [], []
    reservation = dict(id='r', owner_user_id='o', owner_share_bps=share, total_cents=2000)

    def one(conn, query, args):
        if 'from reservations' in query:
            return reservation
        if 'from game_sessions' in query:
            return dict(id='s', ended_at=True, end_reason='completed')
        if 'from owner_settlements' in query and not query.lstrip().startswith('insert'):
            return dict(id='st', status='eligible', owner_cents=2000)
        if 'sum(' in query and 'refunds' in query:
            assert "status='completed'" in query
            assert 'payments' in query
            return dict(refunded_cents=sum(refunds))
        if 'from payments' in query:
            return {'?column?': 1} if sum(refunds) < 2000 else None
        if query.lstrip().startswith('insert'):
            writes.append(args)
            return dict(id='st')
        raise AssertionError(query)

    monkeypatch.setattr(owner_settlements, 'one', one)
    monkeypatch.setattr(owner_settlements, 'all_', lambda *a: [] if approved is None else [
        dict(resolved_at=True, owner_fault='console', owner_approved_cents=approved)])
    monkeypatch.setattr(owner_settlements, 'audit_event', lambda *a, **kw: audits.append(kw))
    monkeypatch.setattr(owner_payouts, 'cancel_stale', lambda conn, **kw: reconciled.append(kw))
    conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchall=lambda: []))
    owner_settlements.refresh(conn, 'r')
    if writes:
        assert writes[-1][-3:] == (expected, status, None)
        assert audits[-1]['details']['owner_cents'] == expected
    else:
        assert expected == 2000 and status == 'eligible'
    if refunds:
        assert reconciled == [dict(settlement_id='st')]


def test_finish_refund_refreshes_after_completed_write(monkeypatch):
    queries, refreshed = [], []

    def execute(query, args):
        queries.append(query)
        return SimpleNamespace(fetchone=lambda: None if 'refund_obligation_resolutions' in query else {'s': 300})

    def refresh(conn, rid):
        assert rid == 'r'
        assert any("update refunds set status='completed'" in q for q in queries)
        refreshed.append(rid)

    monkeypatch.setattr(payments.owner_settlements, 'refresh', refresh)
    monkeypatch.setattr(payments.notifications, 'notify', lambda *a, **kw: None)
    monkeypatch.setattr(payments, 'audit_event', lambda *a, **kw: None)
    monkeypatch.setattr(payments.forced_end, 'sync', lambda *a, **k: None)   # banco simulado: sem sessões
    rf = dict(id='rf', amount_cents=700, requested_by='admin', reason='teste')
    result = payments._finish_refund(SimpleNamespace(execute=execute),
        dict(id='r', status='completed', code='R'),
        dict(id='p', amount_cents=2000, status='approved', user_id='u'), rf, 'provider-rf')
    assert result['status'] == 'completed'
    assert refreshed == ['r']


@pytest.mark.parametrize('settlement', [
    dict(status='eligible', owner_cents=1000),
    dict(status='cancelled', owner_cents=0),
    dict(status='held', owner_cents=2000),
])
def test_dispatch_revalidates_locked_settlement_before_provider(monkeypatch, settlement):
    calls, reconciled = [], []
    payout = dict(id='po', settlement_id='st', owner_user_id='o', amount_cents=2000)

    def execute(query, args):
        if 'where id=%s for update' in query:
            return SimpleNamespace(fetchone=lambda: settlement)
        if query.startswith('select p.* from owner_payouts'):
            return SimpleNamespace(fetchall=lambda: [payout])
        return SimpleNamespace()

    monkeypatch.setattr(owner_payouts, 'cancel_stale', lambda *a, **kw: reconciled.append(kw))
    monkeypatch.setattr(owner_payouts, 'destination', lambda *a: {})
    monkeypatch.setattr(owner_payouts, 'provider', lambda *a: SimpleNamespace(send=lambda *a: calls.append(a)))
    owner_payouts.dispatch(SimpleNamespace(execute=execute))
    assert calls == []
    assert reconciled[-1] == dict(settlement_id='st')


def test_finish_refund_duplicate_confirmation_is_held_and_alerts(monkeypatch):
    queries, notices = [], []
    def execute(query, args=None):
        queries.append(query)
        return SimpleNamespace(fetchone=lambda: {'exists': 1} if 'refund_obligation_resolutions' in query else None)
    monkeypatch.setattr(payments, 'audit_event', lambda *a, **kw: None)
    monkeypatch.setattr(payments.preparation, 'notify_staff', lambda *a, **kw: notices.append(a))
    result = payments._finish_refund(SimpleNamespace(execute=execute),
        dict(id='r', code='R'), dict(id='p'),
        dict(id='rf', amount_cents=700, requested_by=None, reason='teste', obligation_id='ob'), 'duplicado')
    assert result['status'] == 'processing'
    assert any("attempt_until=null" in q for q in queries)
    assert not any("update refunds set status='completed'" in q for q in queries)
    assert len(notices) == 1
