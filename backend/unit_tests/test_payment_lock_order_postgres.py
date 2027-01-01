"""Concorrência financeira com conexões PostgreSQL independentes (BUG-261)."""
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
import os
from pathlib import Path
import sys
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

from fastapi import BackgroundTasks
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.routers import admin, play
from app.services import payments


@pytest.fixture
def postgres():
    dsn = os.getenv('BUG261_TEST_DATABASE_URL')
    if not dsn:
        pytest.fail('Requer PostgreSQL descartável explícito em BUG261_TEST_DATABASE_URL; nenhum fallback permitido')
    config = conninfo_to_dict(dsn)
    assert config.get('host') == '127.0.0.1' and config.get('dbname') == 'bug261_test'
    assert config.get('port', '').isdigit(), 'Exige porta descartável explícita'
    assert 1024 <= int(config['port']) <= 65535 and int(config['port']) not in (5432, 8000)
    assert not config.get('service') and config.get('hostaddr', '127.0.0.1') == '127.0.0.1'
    schema = sql.Identifier(f'bug261_{uuid4().hex}')
    with psycopg.connect(dsn, hostaddr='127.0.0.1', autocommit=True, row_factory=dict_row) as monitor:
        monitor.execute(sql.SQL('create schema {}').format(schema))
        try:
            monitor.execute(sql.SQL('set search_path to {}, pg_catalog').format(schema))
            monitor.execute("""
                create table games (id integer primary key, title text);
                create table consoles (id integer primary key, name text);
                create table reservations (
                    id uuid primary key, user_id uuid, game_id integer, console_id integer,
                    status text, code text, rescheduled_from uuid references reservations,
                    multiplayer_resolution_required boolean not null default false,
                    owner_user_id uuid, owner_share_bps integer, total_cents integer,
                    cancelled_at timestamptz, cancel_reason text, cancelled_by uuid, hold_expires_at timestamptz
                );
                create table payments (
                    id uuid primary key, reservation_id uuid references reservations,
                    user_id uuid, status text, amount_cents integer, provider_payment_id text,
                    approved_at timestamptz, method text, provider text, provider_environment text,
                    is_duplicate boolean not null default false
                );
                create table refunds (
                    id uuid primary key, payment_id uuid references payments, status text,
                    amount_cents integer, requested_by uuid, reason text, attempt_until timestamptz,
                    provider_refund_id text, completed_at timestamptz, error text, obligation_id uuid, legacy_uncertain boolean default true
                );
                create table refund_obligation_resolutions (payment_id uuid, provider_evidence text, obligation_id uuid);
                create table game_sessions (reservation_id uuid, status text, first_connected_at timestamptz);
                create table reservation_holds (reservation_id uuid, released_at timestamptz, release_reason text);
                create table coupon_redemptions (reservation_id uuid, status text, streamer_id uuid, streamer_share_bps integer);
                create table payment_provider_config (
                    id smallint primary key, mp_env text, mp_access_token_enc text,
                    mp_webhook_secret_enc text, key_version text
                );
                insert into payment_provider_config (id) values (1);
                insert into games values (1, 'Jogo');
                insert into consoles values (1, 'Console');
            """)

            @contextmanager
            def transaction():
                with psycopg.connect(dsn, hostaddr='127.0.0.1', row_factory=dict_row) as conn:
                    conn.execute(sql.SQL('set local search_path to {}, pg_catalog').format(schema))
                    conn.execute("set local statement_timeout = '8s'")
                    yield conn

            yield monitor, transaction
        finally:
            monitor.execute(sql.SQL('drop schema {} cascade').format(schema))


class PauseAfterFirstRowLock:
    def __init__(self, conn, locked, resume):
        self.conn = conn
        self.locked = locked
        self.resume = resume

    def execute(self, query, params=None):
        result = self.conn.execute(query, params)
        if not self.locked.is_set() and 'for update' in query.lower():
            self.locked.set()
            assert self.resume.wait(5), 'A confirmação não entrou na janela de concorrência'
        return result


def wait_for_lock(monitor, backend_pids):
    deadline = monotonic() + 5
    while not backend_pids or not monitor.execute(
        "select 1 from pg_stat_activity where pid = any(%s) and wait_event_type='Lock'",
        (list(backend_pids),),
    ).fetchone():
        assert monotonic() < deadline, 'A operação concorrente não esperou pelo lock'
        sleep(.01)


def surface_deadlock(*futures):
    _, unfinished = wait(futures, timeout=10)
    assert not unfinished, 'As transações concorrentes não concluíram'
    for future in futures:
        if isinstance(future.exception(), psycopg.errors.DeadlockDetected):
            future.result()


def no_effect(*args, **kwargs):
    pass


@pytest.mark.parametrize('cancel_as_admin', [True, False], ids=['admin', 'cliente'])
def test_webhook_during_cancellation(postgres, monkeypatch, cancel_as_admin):
    monitor, transaction = postgres
    rid, pid, uid = uuid4(), uuid4(), uuid4()
    monitor.execute(
        "insert into reservations (id, user_id, game_id, console_id, status, code) values (%s,%s,1,1,'pending_payment','TESTE')",
        (rid, uid),
    )
    monitor.execute(
        "insert into payments (id, reservation_id, user_id, status, amount_cents, provider) values (%s,%s,%s,'pending',100,'mercadopago')",
        (pid, rid, uid),
    )
    locked, resume = Event(), Event()
    webhook_backend = []
    refunds = []
    confirmation_states = []

    @contextmanager
    def cancel_transaction():
        with transaction() as conn:
            yield PauseAfterFirstRowLock(conn, locked, resume)

    @contextmanager
    def webhook_transaction():
        with transaction() as conn:
            webhook_backend.append(conn.info.backend_pid)
            yield conn

    def confirm(conn, reservation_id, *args, **kwargs):
        state = conn.execute('select status from reservations where id=%s', (reservation_id,)).fetchone()
        confirmation_states.append(state['status'])
        return 'needs_resolution'

    monkeypatch.setattr(admin if cancel_as_admin else play, 'tx', cancel_transaction)
    monkeypatch.setattr(payments, 'tx', webhook_transaction)
    monkeypatch.setattr(payments, 'get_provider', lambda name, *args: SimpleNamespace(get_payment=lambda _: SimpleNamespace(
        external_reference=pid, status='approved', status_detail='accredited',
        provider_payment_id='simulado', amount_cents=100, method='pix', approved_at=None,
    )))
    monkeypatch.setattr(payments.maintenance, 'lock', no_effect)
    monkeypatch.setattr(payments, 'live_mode_on', lambda conn: False)   # pagamentos reais desligados
    monkeypatch.setattr(payments, 'insert', no_effect)
    monkeypatch.setattr(payments, 'dispatch_refunds', no_effect)
    monkeypatch.setattr(payments.preparation, 'refresh_due', no_effect)
    monkeypatch.setattr(payments.notifications, 'notify', no_effect)
    monkeypatch.setattr(admin, 'audit_event', no_effect)
    monkeypatch.setattr(payments.scheduling, 'recompute_queue', no_effect)
    monkeypatch.setattr(payments.scheduling, 'compact_queue', no_effect)
    monkeypatch.setattr(payments.scheduling, 'confirm_reservation', confirm)
    monkeypatch.setattr(payments, '_request_refund', lambda conn, payment_id, amount, *args: refunds.append((payment_id, amount)))

    cancel = admin.admin_cancel if cancel_as_admin else play.cancel
    body_type = admin.AdminCancelIn if cancel_as_admin else play.CancelIn
    with ThreadPoolExecutor(max_workers=2) as pool:
        cancelled = pool.submit(cancel, rid, body_type(reason='Teste concorrente'), BackgroundTasks(), SimpleNamespace(user_id=str(uid)))
        try:
            assert locked.wait(5), 'O cancelamento não adquiriu o primeiro lock'
            approved = pool.submit(payments.process_mp_notification, 'simulado')
            wait_for_lock(monitor, webhook_backend)
        finally:
            resume.set()
        surface_deadlock(cancelled, approved)
        assert approved.result(timeout=10) == 'approved'
        assert cancelled.result(timeout=10) == ({'ok': True} if cancel_as_admin else {
            'status': 'cancelled', 'message': 'Reserva provisória cancelada.',
        })
    assert confirmation_states == ['cancelled']
    assert refunds == [(pid, 100)]


def test_refund_completion_during_admin_cancellation(postgres, monkeypatch):
    monitor, transaction = postgres
    monitor.execute('alter table game_sessions add column id uuid, add column forced_end_at timestamptz')
    rid, pid, refund_id, uid = uuid4(), uuid4(), uuid4(), uuid4()
    monitor.execute(
        "insert into reservations (id, user_id, game_id, console_id, status, code) values (%s,%s,1,1,'needs_resolution','TESTE')",
        (rid, uid),
    )
    monitor.execute(
        "insert into payments (id, reservation_id, user_id, status, amount_cents, provider) values (%s,%s,%s,'approved',100,'simulated')",
        (pid, rid, uid),
    )
    monitor.execute(
        "insert into refunds (id, payment_id, status, amount_cents, reason) values (%s,%s,'requested',100,'Teste concorrente')",
        (refund_id, pid),
    )
    locked, resume = Event(), Event()
    finalization_backend = []
    provider_calls = []

    @contextmanager
    def cancel_transaction():
        with transaction() as conn:
            yield PauseAfterFirstRowLock(conn, locked, resume)

    @contextmanager
    def refund_transaction():
        with transaction() as conn:
            finalization_backend.append(conn.info.backend_pid)
            yield conn

    def provider_refund(payment_id, amount, idempotency_key):
        provider_calls.append((payment_id, amount, idempotency_key))
        return 'estorno-simulado'

    monkeypatch.setattr(admin, 'tx', cancel_transaction)
    monkeypatch.setattr(payments, 'tx', refund_transaction)
    monkeypatch.setattr(payments, 'get_provider', lambda name: SimpleNamespace(refund=provider_refund))
    monkeypatch.setattr(payments, 'insert', no_effect)
    monkeypatch.setattr(payments, 'audit_event', no_effect)
    monkeypatch.setattr(payments.notifications, 'notify', no_effect)
    monkeypatch.setattr(admin, 'audit_event', no_effect)

    with ThreadPoolExecutor(max_workers=2) as pool:
        cancelled = pool.submit(
            admin.admin_cancel, rid, admin.AdminCancelIn(reason='Teste concorrente', refund=False),
            BackgroundTasks(), SimpleNamespace(user_id=str(uid)),
        )
        try:
            assert locked.wait(5), 'O cancelamento não adquiriu o primeiro lock'
            refunded = pool.submit(payments._dispatch_refund, refund_id)
            wait_for_lock(monitor, finalization_backend)
            # MEL-0012B: a reserva agora serializa também o envio, não só
            # a conclusão. O provedor não deve ser chamado antes de liberá-la.
            assert provider_calls == []
        finally:
            resume.set()
        surface_deadlock(cancelled, refunded)
        assert cancelled.result() == {'ok': True}
        assert refunded.result() is True

    assert provider_calls == [(str(pid), 100, f'refund-{refund_id}')]
    assert monitor.execute('select status from reservations where id=%s', (rid,)).fetchone()['status'] == 'cancelled'
    assert monitor.execute('select status from payments where id=%s', (pid,)).fetchone()['status'] == 'refunded'
    assert monitor.execute('select status from refunds where id=%s', (refund_id,)).fetchone()['status'] == 'completed'
