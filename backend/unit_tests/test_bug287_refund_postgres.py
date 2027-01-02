"""BUG-287: SQL real e concorrência em PostgreSQL exclusivamente descartável."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg.errors import LockNotAvailable

from app.services import owner_payouts, owner_settlements, payments
from app.core.errors import AppError
from test_payment_lock_order_postgres import postgres, wait_for_lock, surface_deadlock


@pytest.fixture
def financial(postgres, monkeypatch):
    monitor, transaction = postgres
    monitor.execute('''
        alter table refunds add column created_at timestamptz default now(), add column cancellation_request_id uuid;
        alter table payments add column created_at timestamptz default now();
        alter table reservations add column owner_payout_days smallint, add column streamer_payout_days smallint;
        alter table game_sessions add column id uuid, add column ended_at timestamptz,
            add column end_reason text;
        create table session_events (session_id uuid, event_type text);
        create table service_incidents (reservation_id uuid, resolved_at timestamptz,
            owner_fault text, owner_approved_cents integer);
        create table cancellation_requests (id uuid, reservation_id uuid, status text, refund_cents integer);
        create table owner_settlement_decisions (settlement_id uuid, action text,
            origin_classification text);
        create table owner_settlements (id uuid primary key default gen_random_uuid(),
            session_id uuid, reservation_id uuid unique, owner_user_id uuid,
            origin text not null default 'session', reference_at timestamptz,
            base_cents integer, owner_share_bps integer, owner_cents integer,
            status text, updated_at timestamptz, hold_reason text,
            version integer not null default 1, released_causes text[] not null default '{}');
        create table owner_payouts (id uuid primary key, settlement_id uuid unique, created_at timestamptz default now(),
            owner_user_id uuid, amount_cents integer check (amount_cents>0), status text,
            scheduled_for timestamptz, updated_at timestamptz, last_error text,
            proof_url text, notes text);
        create table owner_payout_destinations (user_id uuid);
        -- card 661: o repasse consulta os descontos da pessoa antes de pagar (aqui não há nenhum)
        create table payout_discounts (id uuid, owner_user_id uuid, created_at timestamptz);
        create table global_settings (key text primary key, value jsonb);
        insert into global_settings values ('payments_real_since', '"2020-01-01T00:00:00Z"');
    ''')
    rid, pid, sid, stid, poid, uid = [uuid4() for _ in range(6)]
    monitor.execute('''insert into reservations
        (id,user_id,status,code,owner_user_id,owner_share_bps,total_cents)
        values (%s,%s,'completed','BUG287',%s,10000,2000)''', (rid, uid, uid))
    monitor.execute('''insert into payments (id,reservation_id,user_id,status,amount_cents,provider,provider_environment,approved_at)
        values (%s,%s,%s,'approved',2000,'mercadopago','live',now()-interval '8 days')''', (pid, rid, uid))
    monitor.execute("""insert into game_sessions (reservation_id,status,id,ended_at,end_reason)
        values (%s,'completed',%s,now()-interval '2 days','completed')""", (rid, sid))
    monitor.execute('''insert into owner_settlements
        (id,session_id,reservation_id,owner_user_id,base_cents,owner_share_bps,owner_cents,status)
        values (%s,%s,%s,%s,2000,10000,2000,'eligible')''', (stid, sid, rid, uid))
    monitor.execute('''insert into owner_payouts
        (id,settlement_id,owner_user_id,amount_cents,status,scheduled_for)
        values (%s,%s,%s,2000,'scheduled',now())''', (poid, stid, uid))
    audits = []
    for module in (payments, owner_settlements, owner_payouts):
        monkeypatch.setattr(module, 'audit_event', lambda conn, action, *a, **kw: audits.append((action, kw)))
    monkeypatch.setattr(payments.notifications, 'notify', lambda *a, **kw: None)
    monkeypatch.setattr(payments.preparation, 'notify_staff', lambda *a, **kw: None)
    monkeypatch.setattr(payments, 'insert', lambda *a, **kw: None)
    monkeypatch.setattr(payments.settings, 'mp_env', 'live')

    def finish(conn, amount):
        reservation = conn.execute('select * from reservations where id=%s for update', (rid,)).fetchone()
        payment = conn.execute('select * from payments where id=%s for update', (pid,)).fetchone()
        rf = conn.execute('''insert into refunds (id,payment_id,status,amount_cents,reason)
            values (%s,%s,'processing',%s,'BUG287') returning *''', (uuid4(), pid, amount)).fetchone()
        payments._finish_refund(conn, reservation, payment, rf, f"simulated-{rf['id']}")

    return SimpleNamespace(monitor=monitor, transaction=transaction, finish=finish,
                           rid=rid, pid=pid, stid=stid, poid=poid, uid=uid, audits=audits)


@pytest.mark.parametrize('last_amount,expected,status', [(700, 1000, 'eligible'), (1700, 0, 'cancelled')])
def test_multiple_refunds_reconcile_atomically(financial, last_amount, expected, status):
    f = financial
    # Estornos não concluídos não reduzem a apuração.
    f.monitor.execute('''insert into refunds (id,payment_id,status,amount_cents)
        values (%s,%s,'failed',999),(%s,%s,'requested',888)''', (uuid4(), f.pid, uuid4(), f.pid))
    with f.transaction() as conn:
        f.finish(conn, 300)
    with f.transaction() as conn:
        f.finish(conn, last_amount)
    st = f.monitor.execute('select * from owner_settlements').fetchone()
    po = f.monitor.execute('select * from owner_payouts').fetchone()
    assert (st['owner_cents'], st['status'], st['base_cents']) == (expected, status, 2000)
    assert (po['amount_cents'], po['status']) == ((expected, 'scheduled') if expected else (1700, 'cancelled'))
    assert any(action == ('owner.payout_adjusted' if expected else 'owner.payout_cancelled') for action, _ in f.audits)
    count = len(f.audits)
    with f.transaction() as conn:
        owner_settlements.refresh(conn, f.rid)
    assert len(f.audits) == count
    if not expected:
        with pytest.raises(AppError) as error:
            with f.transaction() as conn:
                owner_payouts.mark_paid(conn, f.poid, f.uid, None, 'não pagar')
        assert error.value.code == 'payout_cancelled'


def test_multiplayer_coupon_refund_recalculates_owner_settlement_once(financial):
    """Preço dobrado, cupom e estorno parcial usam o ledger real, sem provedor."""
    f = financial
    f.monitor.execute('''alter table reservations add column player_count smallint default 1,
        add column price_cents integer, add column coupon_id uuid''')
    f.monitor.execute('''update reservations set player_count=2, price_cents=20000,
        total_cents=18000, coupon_id=%s, owner_share_bps=5000 where id=%s''', (uuid4(), f.rid))
    f.monitor.execute('update payments set amount_cents=18000 where id=%s', (f.pid,))
    f.monitor.execute('''update owner_settlements set base_cents=20000, owner_share_bps=5000,
        owner_cents=10000 where id=%s''', (f.stid,))
    f.monitor.execute('update owner_payouts set amount_cents=10000 where id=%s', (f.poid,))
    with f.transaction() as conn:
        f.finish(conn, 9000)
    settlement = f.monitor.execute('select * from owner_settlements where id=%s', (f.stid,)).fetchone()
    payout = f.monitor.execute('select * from owner_payouts where id=%s', (f.poid,)).fetchone()
    assert (settlement['base_cents'], settlement['owner_cents'], settlement['status']) == (20000, 5000, 'eligible')
    assert (payout['amount_cents'], payout['status']) == (5000, 'scheduled')
    assert f.monitor.execute("select count(*) n, sum(amount_cents) amount from refunds where status='completed'").fetchone() == {'n': 1, 'amount': 9000}
    prior_audits = len(f.audits)
    with f.transaction() as conn:
        owner_settlements.refresh(conn, f.rid)
    assert len(f.audits) == prior_audits
    assert f.monitor.execute('select owner_cents, version from owner_settlements where id=%s', (f.stid,)).fetchone() == {
        'owner_cents': 5000, 'version': settlement['version']}


@pytest.mark.parametrize('refund,share,approvals,pending,fault,expected,status', [
    (2000, 10000, [1500], False, 'console', 0, 'cancelled'),
    (1000, 5000, [1500], False, 'console', 500, 'eligible'),
    (1000, 10000, [400], False, 'console', 400, 'eligible'),
    (1000, 10000, [0], False, 'console', 0, 'cancelled'),
    (2000, 10000, [1500], True, 'console', 0, 'held'),
    (1000, 10000, [1500], False, 'renter', 0, 'cancelled'),
    (1000, 10000, [1500, 300], False, 'console', 300, 'eligible'),
    (2000, 10000, [None], True, None, 0, 'held'),
])
def test_incident_approval_capped_by_net_refunds(
        financial, refund, share, approvals, pending, fault, expected, status):
    f = financial
    f.monitor.execute('update reservations set owner_share_bps=%s', (share,))
    for approved in approvals:
        f.monitor.execute('''insert into service_incidents
            (reservation_id,resolved_at,owner_fault,owner_approved_cents)
            values (%s,now(),%s,%s)''', (f.rid, fault, approved))
    if pending:
        f.monitor.execute('insert into service_incidents (reservation_id) values (%s)', (f.rid,))
    with f.transaction() as conn:
        f.finish(conn, refund)
    assert f.monitor.execute('select owner_cents,status from owner_settlements').fetchone() == {
        'owner_cents': expected, 'status': status}
    payout = f.monitor.execute('select amount_cents,status from owner_payouts').fetchone()
    if status == 'eligible':
        assert payout == {'amount_cents': expected, 'status': 'scheduled'}
    else:
        assert payout['status'] == 'cancelled'


@pytest.mark.parametrize('payment_status', ['charged_back', 'pending', 'rejected', 'refunded'])
@pytest.mark.parametrize('refund_status', [None, 'requested', 'processing', 'failed'])
def test_console_approval_without_approved_payment_or_completed_refund_is_held(
        financial, payment_status, refund_status):
    f = financial
    f.monitor.execute('update payments set status=%s', (payment_status,))
    f.monitor.execute('''insert into service_incidents
        (reservation_id,resolved_at,owner_fault,owner_approved_cents)
        values (%s,now(),'console',1500)''', (f.rid,))
    if refund_status:
        f.monitor.execute('''insert into refunds (id,payment_id,status,amount_cents)
            values (%s,%s,%s,1000)''', (uuid4(), f.pid, refund_status))
    with f.transaction() as conn:
        owner_settlements.refresh(conn, f.rid)
    assert f.monitor.execute('select status,owner_cents from owner_settlements').fetchone() == {
        'status': 'held', 'owner_cents': 2000}
    assert f.monitor.execute('select status from owner_payouts').fetchone() == {'status': 'cancelled'}


@pytest.mark.parametrize('amount', [700, 2000])
def test_refund_preserves_already_paid_settlement(financial, amount):
    f = financial
    f.monitor.execute("update owner_settlements set status='paid'")
    f.monitor.execute("update owner_payouts set status='paid'")
    with f.transaction() as conn:
        f.finish(conn, amount)
    assert f.monitor.execute('select status,owner_cents from owner_settlements').fetchone() == {
        'status': 'paid', 'owner_cents': 2000}
    assert f.monitor.execute('select status,amount_cents from owner_payouts').fetchone() == {
        'status': 'paid', 'amount_cents': 2000}
    alerts = [details for action, details in f.audits if action == 'owner.settlement_paid_refund_after']
    assert len(alerts) == 1
    assert alerts[0]['details'] == dict(reservation_id=str(f.rid), owner_cents=2000,
                                      refunded_cents=amount)
    assert not any(action in ('owner.settlement_changed', 'owner.payout_adjusted',
                             'owner.payout_cancelled') for action, _ in f.audits)


def test_paid_without_completed_refunds_has_no_alert(financial):
    f = financial
    f.monitor.execute("update owner_settlements set status='paid'")
    f.monitor.execute("update owner_payouts set status='paid'")
    f.monitor.execute('''insert into refunds (id,payment_id,status,amount_cents)
        values (%s,%s,'failed',999),(%s,%s,'processing',888)''', (uuid4(), f.pid, uuid4(), f.pid))
    with f.transaction() as conn:
        owner_settlements.refresh(conn, f.rid)
    assert f.audits == []


def test_refund_serializes_manual_payment_and_uses_new_amount(financial, monkeypatch):
    f = financial
    locked, resume = Event(), Event()
    waiter, paid_amounts = [], []

    def settle(conn, payout, *args):
        paid_amounts.append(payout['amount_cents'])
        conn.execute("update owner_payouts set status='paid' where id=%s", (payout['id'],))
        conn.execute("update owner_settlements set status='paid' where id=%s", (payout['settlement_id'],))

    monkeypatch.setattr(owner_payouts, '_settle', settle)

    def refund():
        with f.transaction() as conn:
            f.finish(conn, 1000)
            locked.set()
            assert resume.wait(5)

    def pay():
        with f.transaction() as conn:
            waiter.append(conn.info.backend_pid)
            return owner_payouts.mark_paid(conn, f.poid, f.uid, None, 'teste')

    with ThreadPoolExecutor(max_workers=2) as pool:
        refunded = pool.submit(refund)
        try:
            assert locked.wait(5)
            paid = pool.submit(pay)
            wait_for_lock(f.monitor, waiter)
        finally:
            resume.set()
        surface_deadlock(refunded, paid)
        assert paid.result()['status'] == 'paid'
    assert paid_amounts == [1000]


@pytest.mark.parametrize('persistent', [False, True])
def test_refund_nowait_retries_completion_or_resumes_later(financial, monkeypatch, persistent):
    f = financial
    refund_id = uuid4()
    f.monitor.execute('''insert into refunds (id,payment_id,status,amount_cents,reason)
        values (%s,%s,'requested',1000,'BUG287 R3')''', (refund_id, f.pid))
    calls, refunded_keys, attempts = [], set(), []

    def provider_refund(payment_id, amount, key):
        calls.append((amount, key))
        refunded_keys.add(key)  # Provedor idempotente: uma operação por chave.
        return 'simulated-refund'

    monkeypatch.setattr(payments, 'tx', f.transaction)
    monkeypatch.setattr(payments, 'get_provider', lambda *a: SimpleNamespace(refund=provider_refund))
    refresh = owner_settlements.refresh
    clock = payments.time
    # Esgota o prazo sem aguardar 5 s no teste de contenção persistente.
    if persistent:
        ticks = iter([0, 0, 6])
        monkeypatch.setattr(payments, 'time', SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None))

    with f.transaction() as blocker:
        blocker.execute('select id from owner_payouts where id=%s for update', (f.poid,))

        def contended_refresh(conn, rid):
            attempts.append(conn.info.backend_pid)
            try:
                # Reproduz a aquisição NOWAIT de um repasse recém-criado sem
                # travar antes o repasse, como ocorre na janela de schedule_due.
                conn.execute('select id from owner_payouts where settlement_id=%s for update nowait', (f.stid,))
            except LockNotAvailable:
                if not persistent:
                    blocker.rollback()
                raise
            refresh(conn, rid)

        monkeypatch.setattr(owner_settlements, 'refresh', contended_refresh)
        # Exercita também o callback usado pelo endpoint administrativo:
        # contenção esgotada retorna processing, em vez de propagar erro 5xx.
        monkeypatch.setattr(payments, 'after_commit', lambda conn, action: action())
        refund = f.monitor.execute('select * from refunds where id=%s', (refund_id,)).fetchone()
        response = payments.refund_after_commit(f.monitor, refund)
        assert response['status'] == ('processing' if persistent else 'completed')
        assert len(calls) == 1
        state = f.monitor.execute('select * from refunds where id=%s', (refund_id,)).fetchone()
        assert state['status'] == ('processing' if persistent else 'completed')
        if persistent:
            assert state['completed_at'] is None
            assert state['error']
            assert f.monitor.execute('select owner_cents from owner_settlements').fetchone()['owner_cents'] == 2000

    monkeypatch.setattr(payments, 'time', clock)
    monkeypatch.setattr(owner_settlements, 'refresh', refresh)
    assert len(attempts) == 2
    if persistent:
        # Retomada normal do worker após expirar a reivindicação anterior.
        f.monitor.execute("update refunds set attempt_until=clock_timestamp() - interval '1 second' where id=%s", (refund_id,))
        assert payments.dispatch_refunds(f.pid) == 1
    assert refunded_keys == {f'refund-{refund_id}'}
    assert len(calls) == (2 if persistent else 1)
    assert f.monitor.execute('select status from refunds where id=%s', (refund_id,)).fetchone()['status'] == 'completed'
    assert f.monitor.execute('select owner_cents from owner_settlements').fetchone()['owner_cents'] == 1000
    assert f.monitor.execute('select amount_cents from owner_payouts').fetchone()['amount_cents'] == 1000
    assert payments._dispatch_refund(refund_id) is False
    assert len(calls) == (2 if persistent else 1)


def test_approved_cancellation_holds_settlement_after_refund_fails(financial, monkeypatch):
    f = financial
    refund_id = uuid4()
    f.monitor.execute("insert into cancellation_requests (reservation_id, status) values (%s, 'approved')", (f.rid,))
    f.monitor.execute('''insert into refunds (id,payment_id,status,amount_cents,reason)
        values (%s,%s,'requested',2000,'Card 424')''', (refund_id, f.pid))
    with f.transaction() as conn:
        owner_settlements.refresh(conn, f.rid)
    assert f.monitor.execute('select status from owner_settlements').fetchone()['status'] == 'held'
    assert f.monitor.execute('select status from owner_payouts').fetchone()['status'] == 'cancelled'

    monkeypatch.setattr(payments, 'tx', f.transaction)
    monkeypatch.setattr(
        payments,
        'get_provider',
        lambda *a: SimpleNamespace(refund=lambda *args: (_ for _ in ()).throw(AppError(502, 'mp_refund_error', 'Recusado'))),
    )
    assert payments._dispatch_refund(refund_id) is False
    assert f.monitor.execute('select status from refunds where id=%s', (refund_id,)).fetchone()['status'] == 'failed'
    assert f.monitor.execute('select status from owner_settlements').fetchone()['status'] == 'held'


def test_card437_migration_holds_existing_eligible_and_cancels_scheduled(financial):
    # Executa somente a consulta de reavaliação, no esquema descartável da fixture.
    from pathlib import Path
    f = financial
    f.monitor.execute("insert into cancellation_requests (id,reservation_id,status,refund_cents) values (%s,%s,'approved',500)", (uuid4(), f.rid))
    f.monitor.execute("insert into refunds (id,payment_id,status,amount_cents) values (%s,%s,'failed',500)", (uuid4(), f.pid))
    migration = (Path(__file__).resolve().parents[1] / 'migrations/117_refund_cancellation_request.sql').read_text(encoding='utf-8')
    statement = migration[migration.index('with held as ('):]
    with f.transaction() as conn:
        conn.execute(statement)
        conn.execute(statement)
    assert f.monitor.execute('select status from owner_settlements').fetchone()['status'] == 'held'
    assert f.monitor.execute('select status from owner_payouts').fetchone()['status'] == 'cancelled'
