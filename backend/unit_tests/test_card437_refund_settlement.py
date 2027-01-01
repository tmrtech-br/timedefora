import os
import sqlite3
import subprocess
import types
from types import SimpleNamespace

import pytest
from app.services import owner_settlements, owner_payouts


def service():
    if not os.getenv('CARD437_BASE'):
        return owner_settlements
    source = subprocess.check_output(['git', 'show', 'origin/main:backend/app/services/owner_settlements.py'], text=True, encoding='utf8')
    module = types.ModuleType('app.services._card437_base')
    module.__package__ = 'app.services'
    exec(compile(source, '<base>', 'exec'), module.__dict__)
    return module


@pytest.mark.parametrize('refunds,paid,expected', [
    ([('failed', 'cr', 500, 0)], False, 'held'),
    ([('failed', 'cr', 500, 0), ('requested', 'cr', 500, 0)], False, 'held'),
    ([('failed', 'cr', 500, 0), ('completed', 'cr', 500, 0)], False, 'eligible'),
    ([('completed', 'cr', 500, 0), ('requested', 'cr', 200, 0)], False, 'held'),
    ([('failed', 'cr', 500, 0)], True, 'paid'),
    ([('completed', None, 500, 1)], False, 'held'),
    ([('completed', None, 1000, 0)], False, 'cancelled'),
    ([('completed', None, 500, 0)], False, 'held'),
])
def test_cancellation_refund_evidence(monkeypatch, refunds, paid, expected):
    mod = service()
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript('''create table cancellation_requests(id text, reservation_id text, status text, refund_cents integer);
      create table payments(id text, reservation_id text, is_duplicate boolean, amount_cents integer);
      create table refunds(payment_id text, status text, cancellation_request_id text, amount_cents integer);
      insert into cancellation_requests values ('cr','r','approved',500);
      insert into payments values ('p','r',0,1000),('dup','r',1,1000);''')
    for status, request, amount, duplicate in refunds:
        db.execute('insert into refunds values (?,?,?,?)', ('dup' if duplicate else 'p', status, request, amount))
    previous = {'id': 'st', 'status': 'paid' if paid else 'eligible', 'owner_cents': 1000}
    changes = []
    def one(conn, query, args):
        if 'from reservations' in query: return dict(id='r', owner_user_id='o', owner_share_bps=10000, price_cents=1000, total_cents=1000, coupon_id=None)
        if 'from game_sessions' in query: return dict(id='s', ended_at=True, end_reason='completed')
        if 'from owner_settlements' in query: return previous
        if 'sum(' in query: return dict(db.execute(query.replace('%s','?'), args).fetchone())
        if 'from payments' in query: return {'present': 1}
        if query.lstrip().startswith('insert'):
            changes.append(args[6]); return {'id': 'st'}
        raise AssertionError(query)
    def execute(query, args=None):
        if 'from cancellation_requests' in query:
            return db.execute(query.replace('%s','?'), args)
        return SimpleNamespace(fetchall=lambda: [])
    monkeypatch.setattr(mod, 'one', one)
    monkeypatch.setattr(mod, 'all_', lambda *a: [])
    monkeypatch.setattr(mod, 'audit_event', lambda *a, **k: None)
    monkeypatch.setattr(owner_payouts, 'cancel_stale', lambda *a, **k: None)
    mod.refresh(SimpleNamespace(execute=execute), 'r')
    assert (changes[-1] if changes else previous['status']) == expected


def test_retry_refreshes_settlement_and_links_request(monkeypatch):
    from app.services import payments
    events = []
    p = dict(id='p', reservation_id='r', status='approved', amount_cents=1000, is_duplicate=False)
    def execute(query, args):
        if 'select * from payments' in query: result = p
        elif 'from cancellation_requests' in query: result = {'id': 'cr'}
        elif 'coalesce(sum' in query: result = {'s': 0}
        else: result = None
        return SimpleNamespace(fetchone=lambda: result)
    monkeypatch.setattr(payments.forced_end, 'sync', lambda *a, **k: None)   # banco simulado: sem sessões
    from app.services import refund_obligations
    monkeypatch.setattr(refund_obligations, 'for_new_attempt', lambda *a, **k: {'id': 'obligation'})
    monkeypatch.setattr(payments, '_lock_payment_reservation', lambda *a: None)
    monkeypatch.setattr(payments, 'insert', lambda conn, table, data: events.append(('insert', data)) or data)
    monkeypatch.setattr(payments.owner_settlements, 'refresh', lambda conn, rid: events.append(('refresh', rid)))
    payments._request_refund(SimpleNamespace(execute=execute), 'p', 500, 'nova tentativa', 'u', cancellation_request_id='cr')
    assert events[0][1]['cancellation_request_id'] == 'cr'
    assert events[1] == ('refresh', 'r')
