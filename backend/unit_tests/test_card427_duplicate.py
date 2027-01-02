"""Regressões de reversão e apuração de pagamento excedente."""
from types import SimpleNamespace
import sqlite3

import pytest

from app.services import payments, owner_settlements, owner_payouts


@pytest.mark.parametrize('status', ['refunded', 'charged_back'])
@pytest.mark.parametrize('duplicate', [True, False])
def test_webhook_reversal_only_releases_when_no_valid_payment(monkeypatch, status, duplicate):
    releases = []
    payment = dict(id='p', reservation_id='r', user_id='u', status='approved',
                   is_duplicate=duplicate)
    reservation = dict(id='r', status='confirmed', code='R', console_id='c')

    def execute(query, args=None):
        if 'select * from payments where id=' in query:
            result = payment
        elif 'select r.*, g.title' in query:
            result = reservation
        elif 'select 1 from payments' in query:
            result = {'present': 1} if duplicate else None
        else:
            result = None
        return SimpleNamespace(fetchone=lambda: result)

    monkeypatch.setattr(payments.maintenance, 'lock', lambda *a, **k: None)
    monkeypatch.setattr(payments, '_lock_payment_reservation', lambda *a: reservation)
    monkeypatch.setattr(payments, 'insert', lambda *a, **k: None)
    monkeypatch.setattr(payments, 'audit_event', lambda *a, **k: None)
    monkeypatch.setattr(payments.owner_settlements, 'refresh', lambda *a: None)
    monkeypatch.setattr(payments.scheduling, 'release_reservation', lambda *a: releases.append(a))
    monkeypatch.setattr(payments, 'after_commit', lambda *a: None)
    monkeypatch.setattr(payments.forced_end, 'sync', lambda *a, **k: None)   # banco simulado: sem sessões
    monkeypatch.setattr(payments, '_close_rescheduled_reservations', lambda *a: None)   # sem reserva remarcada
    payments.apply_status(SimpleNamespace(execute=execute), 'p', status, 'webhook')
    assert bool(releases) is not duplicate


@pytest.mark.parametrize('paid', [False, True])
def test_duplicate_refund_excluded_from_settlement(monkeypatch, paid):
    writes, audits = [], []
    reservation = dict(id='r', owner_user_id='o', owner_share_bps=3000,
                       price_cents=2000, total_cents=1500, coupon_id='c')

    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('''
        create table payments (id text, reservation_id text, is_duplicate boolean, status text);
        create table refunds (payment_id text, amount_cents integer, status text);
        insert into payments values ('original', 'r', false, 'approved'), ('extra', 'r', true, 'refunded');
        insert into refunds values ('extra', 1500, 'completed');
    ''')

    def one(conn, query, args):
        if 'from reservations' in query:
            return reservation
        if 'from game_sessions' in query:
            return dict(id='s', ended_at=True, end_reason='completed')
        if 'from owner_settlements' in query:
            return dict(id='st', status='paid' if paid else 'eligible', owner_cents=600)
        if 'sum(' in query:
            return dict(db.execute(query.replace('%s', '?'), args).fetchone())
        if 'from payments' in query:
            return {'present': 1}
        if query.lstrip().startswith('insert'):
            writes.append(args)
            return dict(id='st')
        raise AssertionError(query)

    monkeypatch.setattr(owner_settlements, 'one', one)
    monkeypatch.setattr(owner_settlements, 'all_', lambda *a: [])
    monkeypatch.setattr(owner_settlements, 'audit_event', lambda *a, **kw: audits.append(a))
    monkeypatch.setattr(owner_payouts, 'cancel_stale', lambda *a, **kw: None)
    conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchall=lambda: []))
    owner_settlements.refresh(conn, 'r')
    assert not writes
    assert not audits


@pytest.mark.parametrize('duplicate', [False, True])
def test_internal_full_refund_does_not_resolve_for_duplicate(monkeypatch, duplicate):
    queries = []
    def execute(query, args):
        queries.append(query)
        return SimpleNamespace(fetchone=lambda: None if 'refund_obligation_resolutions' in query else {'s': 0})

    monkeypatch.setattr(payments.forced_end, 'sync', lambda *a, **k: None)   # banco simulado: sem sessões
    monkeypatch.setattr(payments, 'insert', lambda *a, **k: None)
    monkeypatch.setattr(payments, 'audit_event', lambda *a, **k: None)
    monkeypatch.setattr(payments.notifications, 'notify', lambda *a, **k: None)
    monkeypatch.setattr(payments.owner_settlements, 'refresh', lambda *a: None)
    payments._finish_refund(SimpleNamespace(execute=execute),
        dict(id='r', status='needs_resolution', code='R'),
        dict(id='p', status='approved', amount_cents=1500, user_id='u', is_duplicate=duplicate),
        dict(id='rf', amount_cents=1500, requested_by=None, reason='teste'), 'provider')
    assert any('update reservations set status=' in q for q in queries) is (not duplicate)


@pytest.mark.parametrize('profile_resolution', [False, True])
def test_duplicate_is_marked_before_refund(monkeypatch, profile_resolution):
    actions = []
    payment = dict(id='p', reservation_id='r', user_id='u', status='pending', amount_cents=1500)
    reservation = dict(id='r', status='confirmed', code='R', profile_resolution_required=profile_resolution)
    def execute(query, args=None):
        if 'select * from payments where id=' in query:
            result = payment
        elif 'select r.*, g.title' in query:
            result = reservation
        elif 'select 1 from payments' in query:
            result = {'present': 1}
        else:
            result = None
        if 'set is_duplicate=true' in query:
            actions.append('marked')
        return SimpleNamespace(fetchone=lambda: result)

    monkeypatch.setattr(payments.maintenance, 'lock', lambda *a, **k: None)
    monkeypatch.setattr(payments, '_lock_payment_reservation', lambda *a: reservation)
    monkeypatch.setattr(payments, 'insert', lambda *a, **k: None)
    monkeypatch.setattr(payments, 'audit_event', lambda *a, **k: None)
    monkeypatch.setattr(payments, '_request_refund', lambda *a: actions.append('refund'))
    monkeypatch.setattr(payments, 'live_mode_on', lambda conn: False)   # pagamentos reais desligados
    payments.apply_status(SimpleNamespace(execute=execute), 'p', 'approved', 'webhook')
    assert actions == ['marked', 'refund']
