"""MEL-0012B: reversões e envio serializados em PostgreSQL descartável."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.errors import AppError
from app.services import payments
from test_bug287_refund_postgres import financial
from test_payment_lock_order_postgres import postgres


@pytest.fixture
def dispatch(financial, monkeypatch):
    f = financial
    f.refund_id = uuid4()
    f.calls = []
    f.open_transactions = []

    @contextmanager
    def transaction():
        with f.transaction() as conn:
            conn.execute('select pg_advisory_xact_lock_shared(1052026)')
            f.open_transactions.append(conn)
            try:
                yield conn
            finally:
                f.open_transactions.pop()
    f.monitor.execute("update payments set provider='simulated'")
    f.monitor.execute('update reservations set game_id=1, console_id=1')
    f.monitor.execute('''create table users (id uuid, booking_blocked_at timestamptz,
        booking_block_reason text)''')
    f.monitor.execute('''insert into refunds (id,payment_id,status,amount_cents,reason)
        values (%s,%s,'requested',1000,'MEL-0012B')''', (f.refund_id, f.pid))
    monkeypatch.setattr(payments, 'tx', transaction)
    monkeypatch.setattr(payments.maintenance, 'lock', lambda *a, **kw: None)

    def refund(*args):
        assert not f.open_transactions, 'Gateway chamado dentro de transação'
        with f.transaction() as conn:
            assert conn.execute('select pg_try_advisory_xact_lock(1052026) ok').fetchone()['ok']
            conn.execute('select id from reservations where id=%s for update nowait', (f.rid,))
            conn.execute('select id from payments where id=%s for update nowait', (f.pid,))
            conn.execute('select id from refunds where id=%s for update nowait', (f.refund_id,))
        f.calls.append(args)
        return 'fake-refund'

    monkeypatch.setattr(payments, 'get_provider', lambda *a: SimpleNamespace(refund=refund))
    return f


def reverse(f, status='charged_back'):
    with f.transaction() as conn:
        payments.apply_status(conn, f.pid, status, 'webhook')


@pytest.mark.parametrize('status', ['charged_back', 'refunded', 'rejected'])
def test_reversal_before_dispatch_never_calls_provider(dispatch, status):
    f = dispatch
    if status == 'rejected':
        f.monitor.execute('update payments set status=%s', (status,))
    else:
        reverse(f, status)
    assert payments._dispatch_refund(f.refund_id) is False
    rf = f.monitor.execute('select * from refunds').fetchone()
    assert rf['id'] == f.refund_id and rf['status'] == 'failed'
    assert status in rf['error'] and rf['completed_at'] is None
    assert f.calls == []
    assert f.audits[-1][0] == 'refund.payment_reversed'


def test_approved_dispatch_completes_once(dispatch):
    f = dispatch
    assert payments._dispatch_refund(f.refund_id) is True
    assert payments._dispatch_refund(f.refund_id) is False
    assert len(f.calls) == 1 and f.calls[0][-1] == f'refund-{f.refund_id}'
    assert f.monitor.execute('select status from refunds').fetchone()['status'] == 'completed'


def test_unknown_result_retries_same_refund_and_key(dispatch, monkeypatch):
    f = dispatch
    calls = []

    def refund(*args):
        calls.append(args)
        if len(calls) == 1:
            raise AppError(502, 'mp_refund_unknown', 'Resultado desconhecido')
        return 'fake-refund'

    monkeypatch.setattr(payments, 'get_provider', lambda *a: SimpleNamespace(refund=refund))
    assert payments._dispatch_refund(f.refund_id) is False
    rf = f.monitor.execute('select * from refunds').fetchone()
    assert rf['status'] == 'processing' and rf['completed_at'] is None
    assert f.monitor.execute('select owner_cents from owner_settlements').fetchone()['owner_cents'] == 2000
    f.monitor.execute("update refunds set attempt_until=now()-interval '1 second'")
    assert payments._dispatch_refund(f.refund_id) is True
    assert [c[-1] for c in calls] == [f'refund-{f.refund_id}'] * 2
    assert f.monitor.execute('select count(*) n from refunds').fetchone()['n'] == 1


def test_reversal_after_send_does_not_complete(dispatch, monkeypatch):
    f = dispatch
    complete = payments._complete_dispatched_refund

    def reversed_completion(*args):
        reverse(f)
        return complete(*args)

    monkeypatch.setattr(payments, '_complete_dispatched_refund', reversed_completion)
    assert payments._dispatch_refund(f.refund_id) is False
    rf = f.monitor.execute('select * from refunds').fetchone()
    assert rf['status'] == 'processing' and rf['completed_at'] is None
    assert rf['provider_refund_id'] == 'fake-refund' and rf['attempt_until'] is None
    assert payments.dispatch_refunds(f.pid) == 0
    assert len(f.calls) == 1


def test_uncertain_previous_send_is_held_after_reversal(dispatch):
    f = dispatch
    f.monitor.execute("update refunds set status='processing', attempt_until=now()-interval '1 second'")
    reverse(f)
    assert payments._dispatch_refund(f.refund_id) is False
    rf = f.monitor.execute('select * from refunds').fetchone()
    assert rf['status'] == 'processing' and rf['attempt_until'] is None
    assert f.calls == []


@pytest.mark.parametrize('previous_status,expected', [('requested', 'failed'), ('processing', 'processing')])
def test_reversal_between_claim_commit_and_send(dispatch, monkeypatch, previous_status, expected):
    f = dispatch
    f.monitor.execute("update refunds set status=%s, attempt_until=now()-interval '1 second'", (previous_status,))
    transactions = []

    @contextmanager
    def transaction():
        first = not transactions
        transactions.append(True)
        with f.transaction() as conn:
            yield conn
        if first:
            reverse(f)

    monkeypatch.setattr(payments, 'tx', transaction)
    assert payments._dispatch_refund(f.refund_id) is False
    assert f.calls == []
    rf = f.monitor.execute('select * from refunds').fetchone()
    assert rf['status'] == expected and rf['attempt_until'] is None
    assert 'charged_back' in rf['error']


def test_apply_status_does_not_wait_for_gateway(dispatch, monkeypatch):
    f = dispatch
    sending, resume = Event(), Event()

    def refund(*args):
        assert not f.open_transactions
        f.calls.append(args)
        sending.set()
        assert resume.wait(5)
        return 'fake-refund'

    def chargeback():
        with f.transaction() as conn:
            payments.apply_status(conn, f.pid, 'charged_back', 'webhook')

    monkeypatch.setattr(payments, 'get_provider', lambda *a: SimpleNamespace(refund=refund))
    with ThreadPoolExecutor(max_workers=2) as pool:
        sent = pool.submit(payments._dispatch_refund, f.refund_id)
        try:
            assert sending.wait(5)
            reversed_payment = pool.submit(chargeback)
            reversed_payment.result(timeout=3)
            assert not resume.is_set()
        finally:
            resume.set()
        reversed_payment.result(timeout=10)
        sent.result(timeout=10)
    assert f.monitor.execute('select status from payments').fetchone()['status'] == 'charged_back'
    assert len(f.calls) == 1
    rf = f.monitor.execute('select * from refunds').fetchone()
    assert rf['status'] == 'processing' and rf['attempt_until'] is None
    assert rf['completed_at'] is None


def test_unknown_response_stops_replay_after_max_age(dispatch, monkeypatch):
    f = dispatch
    f.monitor.execute("update refunds set created_at=clock_timestamp()-interval '16 minutes'")

    def refund(*args):
        assert not f.open_transactions
        f.calls.append(args)
        raise AppError(502, 'mp_refund_unknown', 'Resposta não confirmada')

    monkeypatch.setattr(payments, 'get_provider', lambda *a: SimpleNamespace(refund=refund))
    assert payments._dispatch_refund(f.refund_id) is False
    rf = f.monitor.execute('select * from refunds').fetchone()
    assert rf['status'] == 'processing' and rf['attempt_until'] is None
    assert 'equipe deve conferir o estorno' in rf['error'] and rf['completed_at'] is None
    assert f.audits[-1][0] == 'refund.reconciliation_required'
    assert payments.dispatch_refunds(f.pid) == 0
    assert payments._dispatch_refund(f.refund_id) is False
    assert len(f.calls) == 1
