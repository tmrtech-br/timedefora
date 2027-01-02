import ast
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest
from app.services import payments, owner_settlements


@pytest.mark.parametrize('path,count', [
    ('backend/app/routers/admin.py', 2),        # card 657: incidente e _refund_balance
    ('backend/app/services/recovery.py', 1),
])
def test_selects_original_payment_over_failed_duplicate(path, count):
    tree = ast.parse(Path(path).read_text(encoding='utf-8'))
    queries = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
               and 'select * from payments where reservation_id=%s' in n.value and "status='approved'" in n.value]
    assert len(queries) == count
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript("""create table payments(id text, reservation_id text, status text, is_duplicate boolean, created_at integer, approved_at integer);
        insert into payments values ('duplicate','r','approved',1,2,2),('original','r','approved',0,1,1);""")
    for query in queries:
        assert db.execute(query.replace('%s', '?'), ('r',)).fetchone()['id'] == 'original'


def test_duplicate_refund_not_blocked_by_rescheduled_credit(monkeypatch):
    p = dict(id='dup', reservation_id='r', status='approved', amount_cents=1000, is_duplicate=True)
    def execute(query, args):
        if 'select * from payments' in query: result = p
        elif 'with recursive replacements' in query: result = {'id': 'replacement'}
        elif 'coalesce(sum' in query: result = {'s': 0}
        else: result = None
        return SimpleNamespace(fetchone=lambda: result)
    from app.services import refund_obligations
    monkeypatch.setattr(refund_obligations, 'for_new_attempt', lambda *a, **k: {'id': 'obligation'})
    monkeypatch.setattr(payments, '_lock_payment_reservation', lambda *a: None)
    monkeypatch.setattr(payments, 'insert', lambda conn, table, data: data)
    monkeypatch.setattr(owner_settlements, 'refresh', lambda *a: None)
    assert payments._request_refund(SimpleNamespace(execute=execute), 'dup', 1000, 'duplicado', None)['status'] == 'requested'


def test_approved_without_payment_does_not_hold(monkeypatch):
    from test_card437_refund_settlement import service
    mod = service()
    db = sqlite3.connect(':memory:')
    db.executescript("create table cancellation_requests(id text, reservation_id text, status text, refund_cents integer); create table payments(id text, reservation_id text, is_duplicate boolean, amount_cents integer); create table refunds(payment_id text, status text, cancellation_request_id text, amount_cents integer); insert into cancellation_requests values ('cr','r','approved',null);")
    writes=[]
    pending_cancel=[]
    def one(conn, query, args):
        if 'from reservations' in query: return dict(id='r', owner_user_id='o', owner_share_bps=5000, price_cents=1000, total_cents=0, coupon_id='c')
        if 'from game_sessions' in query: return dict(id='s', ended_at=True, end_reason='completed')
        if 'from owner_settlements' in query: return None
        if 'sum(' in query: return {'refunded_cents': 0}
        if 'from payments' in query: return None
        if query.lstrip().startswith('insert'): writes.append(args); return {'id':'st'}
        raise AssertionError(query)
    def execute(query, args=None):
        if 'from cancellation_requests' in query:
            rows = db.execute(query.replace('%s','?'), args).fetchall()
            pending_cancel.append(bool(rows))
            return SimpleNamespace(fetchall=lambda: rows)
        return SimpleNamespace(fetchall=lambda: [])
    monkeypatch.setattr(mod, 'one', one)
    monkeypatch.setattr(mod, 'all_', lambda *a: [])
    monkeypatch.setattr(mod, 'audit_event', lambda *a, **kw: None)
    monkeypatch.setattr(mod.owner_payouts, 'cancel_stale', lambda *a, **kw: None)
    mod.refresh(SimpleNamespace(execute=execute), 'r')
    assert pending_cancel == [False]
    assert writes[0][6] == 'held'
    assert writes[0][7] == 'Cupom integral, sem pagamento no provedor; revisão humana necessária.'


def test_migration_reconciles_old_settlements_with_lock_timeout():
    text = Path('backend/migrations/117_refund_cancellation_request.sql').read_text(encoding='utf-8').lower()
    assert "set local lock_timeout" in text
    assert "update owner_settlements" in text
    assert "update owner_payouts" in text
