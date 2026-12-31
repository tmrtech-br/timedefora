"""Concorrência com cluster temporário próprio, nunca com DSN externo."""
import concurrent.futures
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import subprocess
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services import mel0049_gate as gate


@pytest.fixture
def postgres(tmp_path):
    psycopg = pytest.importorskip('psycopg')
    pg_bin = os.environ.get('MEL0049_PG_BIN')
    if not pg_bin:
        pytest.skip('MEL0049_PG_BIN não configurado')
    executable = lambda name: str(Path(pg_bin) / (name + ('.exe' if os.name == 'nt' else '')))
    data = tmp_path / 'data'
    subprocess.run([executable('initdb'), '-D', str(data), '-U', 'postgres', '--auth=trust', '--no-locale', '--encoding=UTF8'],
                   check=True, capture_output=True)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    if port in (8000, 8765, 8770, 5432, 5433):
        pytest.fail('Porta reservada escolhida; tente novamente')
    subprocess.run([executable('pg_ctl'), '-D', str(data), '-l', str(tmp_path / 'postgres.log'),
                    '-o', f'-h 127.0.0.1 -p {port}', '-w', 'start'], check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    dsn = f'host=127.0.0.1 port={port} user=postgres dbname=postgres connect_timeout=3'
    try:
        with psycopg.connect(dsn) as conn:
            actual = conn.execute('show data_directory').fetchone()[0]
            assert Path(actual).resolve() == data.resolve()
            conn.execute('create table public.physical_console_devices (id uuid primary key)')
            conn.execute('create table public.consoles (id uuid primary key, physical_device_id uuid not null references public.physical_console_devices(id), owner_user_id uuid)')
            conn.execute('''create table public.operational_leases (generation bigint primary key, console_id uuid not null,
                agent_id uuid not null, binding text not null, released_at timestamptz, expires_at timestamptz not null)''')
            conn.execute('create table public.console_agents (id uuid primary key, credential_hash text not null)')
            conn.execute('''create table public.audit_logs (source text, action text, table_name text,
                record_id text, actor_user_id uuid, actor_ip text, request_id text, reason text, details jsonb)''')
            # Esquema mínimo do teste, sem aplicar a migração do produto.
            conn.execute('''create table public.multiplayer_session_gates (
                console_id uuid primary key references public.consoles(id),
                physical_device_id uuid not null unique references public.physical_console_devices(id),
                state text not null, generation bigint not null default 0, attempts smallint not null default 0,
                interval_seconds integer not null default 10, retry_seconds integer not null default 30,
                closed_at timestamptz, opened_at timestamptz, retry_after timestamptz,
                agent_id uuid, agent_boot_id uuid, lease_generation bigint, updated_at timestamptz not null default clock_timestamp())''')
        yield psycopg, dsn
    finally:
        subprocess.run([executable('pg_ctl'), '-D', str(data), '-m', 'fast', '-w', 'stop'],
                       check=True, capture_output=True)


def test_concurrent_open_claim_and_restart_fence(postgres):
    psycopg, dsn = postgres
    console, alias, physical = uuid4(), uuid4(), uuid4()
    with psycopg.connect(dsn) as conn:
        conn.execute('insert into physical_console_devices(id) values (%s)', (physical,))
        conn.execute('insert into consoles(id,physical_device_id) values (%s,%s),(%s,%s)', (console, physical, alias, physical))
        conn.execute("insert into multiplayer_session_gates(console_id,physical_device_id,state) values (%s,%s,'ready')", (console, physical))
    claimed = threading.Event()
    release = threading.Event()
    def first():
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            result = gate.transition_locked(conn, console, 'begin')
            claimed.set()
            assert release.wait(5)
            return result.generation
    def second():
        assert claimed.wait(5)
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            return gate.transition_locked(conn, alias, 'begin')
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(first)
        b = pool.submit(second)
        assert claimed.wait(5)
        release.set()
        generation = a.result(timeout=5)
        with pytest.raises(ValueError, match='indisponível'):
            b.result(timeout=5)
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
        assert gate.transition_locked(conn, console, 'restarted').state == gate.State.BLOCKED
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
        with pytest.raises(ValueError, match='obsoleto'):
            gate.transition_locked(conn, console, 'opened', generation=generation)


def test_persisted_retry_allows_one_attempt_after_interval(postgres):
    psycopg, dsn = postgres
    console, physical = uuid4(), uuid4()
    with psycopg.connect(dsn) as conn:
        conn.execute('insert into physical_console_devices(id) values (%s)', (physical,))
        conn.execute('insert into consoles(id,physical_device_id) values (%s,%s)', (console, physical))
        conn.execute("""insert into multiplayer_session_gates(console_id,physical_device_id,state,closed_at)
                        values (%s,%s,'waiting',clock_timestamp()-interval '11 seconds')""", (console, physical))
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
        first = gate.transition_locked(conn, console, 'begin')
        waiting = gate.transition_locked(conn, console, 'failed', generation=first.generation,
                                         clean=True, retry_seconds=30)
        assert waiting.state == gate.State.RETRY_WAIT
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
        with pytest.raises(ValueError, match='Intervalo'):
            gate.transition_locked(conn, console, 'begin')
    with psycopg.connect(dsn) as conn:
        conn.execute("update multiplayer_session_gates set retry_after=clock_timestamp()-interval '1 second' where console_id=%s", (console,))
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
        second = gate.transition_locked(conn, console, 'begin')
        assert second.attempts == 2
        assert gate.transition_locked(conn, console, 'failed', generation=second.generation,
                                      clean=True).state == gate.State.BLOCKED
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
        with pytest.raises(ValueError, match='indisponível'):
            gate.transition_locked(conn, console, 'begin')


def test_manual_release_requires_no_session_or_lease_on_any_alias(postgres):
    from app.core.errors import AppError
    psycopg, dsn = postgres
    console, alias, physical, agent = uuid4(), uuid4(), uuid4(), uuid4()
    with psycopg.connect(dsn) as conn:
        conn.execute('create table game_sessions (console_id uuid, status text)')
        conn.execute('insert into physical_console_devices(id) values (%s)', (physical,))
        conn.execute('insert into consoles(id,physical_device_id) values (%s,%s),(%s,%s)',
                     (console, physical, alias, physical))
        conn.execute("insert into multiplayer_session_gates(console_id,physical_device_id,state) values (%s,%s,'blocked')",
                     (console, physical))
    for index, state in enumerate(('blocked', 'opening', 'active', 'guest_active'), 1):
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            conn.execute('update multiplayer_session_gates set state=%s', (state,))
            assert gate.manual_release_locked(conn, console, 'Conferência manual concluída') == index
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
        assert conn.execute("select count(*) n from audit_logs where action='console.multiplayer_gate_released'").fetchone()['n'] == 4
        conn.execute("update multiplayer_session_gates set state='active'")
        conn.execute("insert into game_sessions values (%s,'active')", (alias,))
        with pytest.raises(AppError) as active:
            gate.manual_release_locked(conn, console, 'Conferência manual concluída')
        assert active.value.code == 'active_session'
        conn.execute('delete from game_sessions')
        conn.execute("insert into operational_leases values (12,%s,%s,'binding',null,clock_timestamp()-interval '1 second')",
                     (alias, agent))
        with pytest.raises(AppError) as lease:
            gate.manual_release_locked(conn, console, 'Conferência manual concluída')
        assert lease.value.code == 'operation_cleanup_pending'
        conn.execute('delete from operational_leases')
        for state in ('waiting', 'retry_wait'):
            conn.execute('update multiplayer_session_gates set state=%s', (state,))
            with pytest.raises(AppError) as waiting:
                gate.manual_release_locked(conn, console, 'Conferência manual concluída')
            assert waiting.value.code == 'gate_not_blocked'


def test_enroll_allows_owner_on_alias_but_requires_no_active_session(postgres):
    from app.core.errors import AppError
    psycopg, dsn = postgres
    console, alias, physical, owner = uuid4(), uuid4(), uuid4(), uuid4()
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
        conn.execute('insert into physical_console_devices(id) values (%s)', (physical,))
        conn.execute('insert into consoles(id,physical_device_id,owner_user_id) values (%s,%s,null),(%s,%s,%s)',
                     (console, physical, alias, physical, owner))
        conn.execute('create table game_sessions (console_id uuid, status text)')
        conn.execute("insert into game_sessions values (%s,'active')", (alias,))
        with pytest.raises(AppError) as error:
            gate.enroll_locked(conn, console, 'Identidade física conferida')
        assert error.value.code == 'active_session'
        conn.execute("update game_sessions set status='ended' where console_id=%s", (alias,))
        assert gate.enroll_locked(conn, console, 'Identidade física conferida') == 0
        row = conn.execute('select state,physical_device_id from multiplayer_session_gates').fetchone()
        assert row == {'state': 'blocked', 'physical_device_id': physical}


def test_multiplayer_refund_serializes_duplicate_requests(postgres, monkeypatch):
    from app.services import forced_end, owner_settlements, recovery
    psycopg, dsn = postgres
    reservation, payment = uuid4(), uuid4()
    with psycopg.connect(dsn) as conn:
        conn.execute('''create table reservations (id uuid primary key, player_count int, status text,
            minutes int, resolution_notes text, multiplayer_resolution_required boolean default false,
            rescheduled_from uuid)''')
        conn.execute('''create table payments (id uuid primary key, reservation_id uuid, status text,
            is_duplicate boolean, amount_cents integer, approved_at timestamptz)''')
        conn.execute('''create table refunds (id uuid primary key default gen_random_uuid(), payment_id uuid,
            reservation_id uuid, status text, amount_cents integer, reason text, requested_by uuid,
            incident_id uuid, intent_id uuid, cancellation_request_id uuid, created_at timestamptz default now())''')
        conn.execute('''create table game_sessions (reservation_id uuid, status text, end_reason text,
            seconds_used integer, uncredited_seconds integer)''')
        conn.execute("insert into reservations values (%s,2,'completed',30,null,false,null)", (reservation,))
        conn.execute("insert into payments values (%s,%s,'approved',false,18000,now())", (payment, reservation))
        conn.execute("insert into game_sessions values (%s,'ended','failure',600,0)", (reservation,))
    # SQL real de create_refund, sem envio ao provedor e sem gravar liquidação fora do esquema mínimo.
    monkeypatch.setattr(recovery.payments, 'refund_after_commit', lambda conn, refund: refund)
    monkeypatch.setattr(owner_settlements, 'refresh', lambda *args, **kwargs: None)
    monkeypatch.setattr(forced_end, 'sync', lambda *args, **kwargs: None)
    barrier = threading.Barrier(2)
    def attempt():
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            r = conn.execute('select * from reservations where id=%s', (reservation,)).fetchone()
            barrier.wait(timeout=5)
            return recovery.refund_multiplayer_failure(conn, r)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result(timeout=10) for f in (pool.submit(attempt), pool.submit(attempt))]
    assert sum(result is not None for result in results) == 1
    with psycopg.connect(dsn) as conn:
        assert conn.execute('select count(*),sum(amount_cents) from refunds').fetchone() == (1, 12000)


def test_sale_lock_serializes_gate_transition_across_aliases(postgres):
    psycopg, dsn = postgres
    console, alias, physical = uuid4(), uuid4(), uuid4()
    with psycopg.connect(dsn) as conn:
        conn.execute('insert into physical_console_devices(id) values (%s)', (physical,))
        conn.execute('insert into consoles(id,physical_device_id) values (%s,%s),(%s,%s)',
                     (console, physical, alias, physical))
        conn.execute("insert into multiplayer_session_gates(console_id,physical_device_id,state) values (%s,%s,'ready')",
                     (console, physical))
    entered, completed = threading.Event(), threading.Event()
    def opening():
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            entered.set()
            result = gate.transition_locked(conn, alias, 'begin')
        completed.set()
        return result
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as sale:
            sale.execute('select id from consoles where id=%s for update', (console,))
            gate.lock_for_sale(sale, [console])
            task = pool.submit(opening)
            assert entered.wait(5)
            assert not completed.wait(.2)
        assert task.result(timeout=5).state == gate.State.OPENING


def test_concurrent_authenticated_open_and_local_close(postgres, monkeypatch):
    from app.core import db
    from app.core.errors import AppError
    from app.services import consoles, operational_leases
    psycopg, dsn = postgres
    console, alias, physical, agent, boot = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    binding = 'a' * 64
    with psycopg.connect(dsn) as conn:
        conn.execute('insert into physical_console_devices(id) values (%s)', (physical,))
        conn.execute('insert into consoles(id,physical_device_id) values (%s,%s),(%s,%s)',
                     (console, physical, alias, physical))
        conn.execute("insert into multiplayer_session_gates(console_id,physical_device_id,state) values (%s,%s,'ready')",
                     (console, physical))
        conn.execute("""insert into operational_leases(generation,console_id,agent_id,binding,expires_at)
                        values (12,%s,%s,%s,clock_timestamp()+interval '1 minute')""", (console, agent, binding))
    @contextmanager
    def tx():
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            yield conn
    monkeypatch.setattr(db, 'tx', tx)
    monkeypatch.setattr(consoles, 'console_ref', lambda *_: object())
    monkeypatch.setattr(operational_leases, '_context', lambda *_: (None, None, binding))
    initial = {'console_id': console, 'lease_generation': 12, 'binding': binding,
               'gate_generation': 0, 'operation': 'begin', 'clean': False, 'agent_boot_id': boot}
    barrier = threading.Barrier(2)
    def begin():
        barrier.wait(timeout=5)
        try:
            return gate.agent_signal(agent, initial)
        except AppError as error:
            return error.code
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result(timeout=5) for f in (pool.submit(begin), pool.submit(begin))]
    assert results.count('gate_generation_rejected') == 1
    assert {'state': 'opening', 'generation': 1} in results
    current = dict(initial, gate_generation=1, operation='opened')
    assert gate.agent_signal(agent, current) == {'state': 'active', 'generation': 1}
    with psycopg.connect(dsn) as conn:
        query = 'select c.id from consoles c where ' + gate.sale_guard_sql()
        assert {row[0] for row in conn.execute(query)} == {console, alias}
        conn.execute("update operational_leases set expires_at=clock_timestamp()-interval '1 second' where generation=12")
        assert conn.execute(query).fetchall() == []
        conn.execute("update operational_leases set expires_at=clock_timestamp()+interval '1 minute' where generation=12")
    with pytest.raises(AppError):
        gate.agent_signal(agent, dict(current, console_id=alias))
    assert gate.agent_signal(agent, dict(current, operation='guest_begin')) == {'state': 'guest_active', 'generation': 1}
    with psycopg.connect(dsn) as conn:
        assert conn.execute('select c.id from consoles c where ' + gate.sale_guard_sql()).fetchall() == []
    with pytest.raises(AppError):
        gate.agent_signal(agent, dict(current, operation='closed', clean=True, agent_boot_id=uuid4()))
    assert gate.agent_signal(agent, dict(current, operation='closed', clean=True)) == {'state': 'waiting', 'generation': 1}
    with pytest.raises(AppError):
        gate.agent_signal(agent, dict(current, operation='begin'))
    with psycopg.connect(dsn) as conn:
        assert {row[0] for row in conn.execute('select c.id from consoles c where ' + gate.sale_guard_sql())} == {console, alias}
        conn.execute("update multiplayer_session_gates set closed_at=clock_timestamp()-interval '11 seconds'")
    assert gate.agent_signal(agent, dict(current, operation='begin')) == {'state': 'opening', 'generation': 2}
    next_open = dict(current, gate_generation=2, operation='opened')
    assert gate.agent_signal(agent, next_open) == {'state': 'active', 'generation': 2}
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
        gate.agent_restarted(conn, agent, uuid4())
        row = conn.execute('select state,generation from multiplayer_session_gates where console_id=%s', (console,)).fetchone()
        assert row == {'state': 'blocked', 'generation': 3}
    with pytest.raises(AppError):
        gate.agent_signal(agent, dict(current, operation='closed', clean=True))


@pytest.mark.parametrize('lose_response', [False, True])
def test_link_signals_cross_authenticated_api_and_persist(postgres, monkeypatch, lose_response):
    import httpx
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.core import db, security
    from app.routers import play
    from app.services import consoles, operational_leases
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'agent'))
    from consoleagent.links import LinkError, PsnLink
    from consoleagent.multiplayer_gate import GateSignals

    psycopg, dsn = postgres
    console, physical, agent = uuid4(), uuid4(), uuid4()
    token, binding = 'synthetic-agent-token', 'b' * 64
    with psycopg.connect(dsn) as conn:
        conn.execute('insert into physical_console_devices(id) values (%s)', (physical,))
        conn.execute('insert into consoles(id,physical_device_id) values (%s,%s)', (console, physical))
        conn.execute('insert into console_agents(id,credential_hash) values (%s,%s)', (agent, security.sha256(token)))
        conn.execute("insert into multiplayer_session_gates(console_id,physical_device_id,state) values (%s,%s,'ready')",
                     (console, physical))
        conn.execute("""insert into operational_leases(generation,console_id,agent_id,binding,expires_at)
                        values (12,%s,%s,%s,clock_timestamp()+interval '1 minute')""", (console, agent, binding))
    @contextmanager
    def tx(*args, **kwargs):
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            yield conn
    monkeypatch.setattr(db, 'tx', tx)
    monkeypatch.setattr(play, 'tx', tx)
    monkeypatch.setattr(consoles, 'console_ref', lambda *_: object())
    monkeypatch.setattr(operational_leases, '_context', lambda *_: (None, None, binding))
    app = FastAPI()
    app.include_router(play.router)
    client = TestClient(app)
    def post(url, **kwargs):
        response = client.post('/agents/multiplayer-gate/signal', json=kwargs['json'], headers=kwargs['headers'])
        if lose_response and kwargs['json']['operation'] == 'opened':
            raise httpx.ReadTimeout('resposta perdida após commit')
        return response
    grant = {'console_id': str(console), 'generation': 12, 'binding': binding}
    link = PsnLink()
    link._multiplayer_gate = GateSignals('https://example.invalid', token, grant, 0, post=post)
    def start(*args):
        link._connection = SimpleNamespace(done=lambda: False)
        return 'accepted'
    monkeypatch.setattr(link, '_start_without_gate', start)
    monkeypatch.setattr(link, '_stop_without_gate', lambda: None)
    if lose_response:
        with pytest.raises(LinkError):
            link.start(SimpleNamespace(platform='PS5', route='internet_psn'))
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            assert conn.execute('select state from multiplayer_session_gates').fetchone()['state'] == 'blocked'
        return
    assert link.start(SimpleNamespace(platform='PS5', route='internet_psn')) == 'accepted'
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
        assert conn.execute('select state from multiplayer_session_gates').fetchone()['state'] == 'active'
    link.stop()
    with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
        assert conn.execute('select state from multiplayer_session_gates').fetchone()['state'] == 'waiting'
