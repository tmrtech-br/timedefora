"""Card 401: conexão presa em "idle in transaction" quando o handler para/cliente cai no meio.

Reproduz com PostgreSQL descartável (BUG261_TEST_DATABASE_URL) e prova que a conexão volta ao pool.
Não prova o comportamento do pooler Supabase em produção (ver descrição do PR).
"""
import asyncio
import logging
import os
import threading
import time
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.core import db, db_pool
from app.core.context import route_var
from app.core.db_pool import ObservedConnectionPool


@pytest.fixture
def dsn():
    value = os.getenv('BUG261_TEST_DATABASE_URL')
    if not value:
        pytest.fail('Requer PostgreSQL descartável explícito em BUG261_TEST_DATABASE_URL; nenhum fallback permitido')
    config = conninfo_to_dict(value)
    assert config.get('host') == '127.0.0.1' and config.get('dbname') == 'bug261_test'
    assert int(config['port']) not in (5432, 8000)
    return value


@pytest.fixture
def pool(dsn, monkeypatch):
    app_name = f'leak401-{uuid4().hex[:12]}'
    created = ObservedConnectionPool(
        dsn, min_size=1, max_size=2, timeout=3, open=True, name='teste401',
        kwargs={'row_factory': dict_row, 'autocommit': True, 'prepare_threshold': None, 'application_name': app_name})
    created.wait(timeout=5)
    created.app_name = app_name
    monkeypatch.setattr(db, '_pool', created)
    monkeypatch.setattr(db_pool, '_nested_warned', set())
    yield created
    created.close()


@pytest.fixture
def monitor(dsn):
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as conn:
        yield conn


def states(monitor, pool) -> list[str]:
    rows = monitor.execute('select state from pg_stat_activity where application_name=%s and pid<>pg_backend_pid()',
                           (pool.app_name,)).fetchall()
    return [r['state'] for r in rows]


def wait_until(predicate, timeout=6.0, step=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def stalled_handler(started: threading.Event, release: threading.Event, outcome: dict, **tx_kwargs):
    """Handler cujo cliente/agente caiu: a thread para com a conexão na mão e só volta depois."""
    try:
        with db.tx(**tx_kwargs) as conn:
            conn.execute('select 1')
            started.set()
            release.wait(15)
            conn.execute('select 2')
    except BaseException as exc:  # noqa: BLE001 - o teste inspeciona o tipo
        outcome['error'] = exc
    finally:
        started.set()


# ------------------------------------------------------------------ C1: rede de segurança no banco
def test_tx_applies_guard_timeouts_only_inside_the_transaction(pool, monkeypatch):
    monkeypatch.setattr(settings, 'db_tx_idle_timeout_ms', 60000)
    monkeypatch.setattr(settings, 'db_tx_lock_timeout_ms', 15000)
    with db.tx() as conn:
        assert conn.execute('show idle_in_transaction_session_timeout').fetchone()['idle_in_transaction_session_timeout'] == '1min'
        assert conn.execute('show lock_timeout').fetchone()['lock_timeout'] == '15s'
    with pool.connection() as conn:   # SET LOCAL não vaza para a próxima transação da mesma conexão
        assert conn.execute('show idle_in_transaction_session_timeout').fetchone()['idle_in_transaction_session_timeout'] == '0'
        assert conn.execute('show lock_timeout').fetchone()['lock_timeout'] == '0'


def test_per_transaction_override_and_disable(pool, monkeypatch):
    monkeypatch.setattr(settings, 'db_tx_idle_timeout_ms', 60000)
    monkeypatch.setattr(settings, 'db_tx_lock_timeout_ms', 15000)
    with db.tx(idle_timeout_ms=5000, lock_timeout_ms=0) as conn:
        assert conn.execute('show idle_in_transaction_session_timeout').fetchone()['idle_in_transaction_session_timeout'] == '5s'
        assert conn.execute('show lock_timeout').fetchone()['lock_timeout'] == '0'  # 0 = sem limite nesta transação
    monkeypatch.setattr(settings, 'db_tx_idle_timeout_ms', 0)
    monkeypatch.setattr(settings, 'db_tx_lock_timeout_ms', 0)
    with db.tx() as conn:
        assert conn.execute('show idle_in_transaction_session_timeout').fetchone()['idle_in_transaction_session_timeout'] == '0'


def test_control_without_guard_the_stalled_transaction_leaks(pool, monitor, monkeypatch):
    """Reproduz o incidente: sem o limite, a conexão fica 'idle in transaction' enquanto a thread estiver parada."""
    monkeypatch.setattr(settings, 'db_tx_idle_timeout_ms', 0)
    monkeypatch.setattr(settings, 'db_tx_slow_log_seconds', 0)
    started, release, outcome = threading.Event(), threading.Event(), {}
    worker = threading.Thread(target=stalled_handler, args=(started, release, outcome))
    worker.start()
    try:
        assert started.wait(5)
        assert wait_until(lambda: 'idle in transaction' in states(monitor, pool))
        time.sleep(1.5)
        assert 'idle in transaction' in states(monitor, pool)   # continua presa: não há quem a solte
    finally:
        release.set()
        worker.join(10)
    assert 'error' not in outcome
    assert wait_until(lambda: 'idle in transaction' not in states(monitor, pool))


def test_stalled_transaction_is_terminated_and_pool_recovers(pool, monitor, monkeypatch):
    monkeypatch.setattr(settings, 'db_tx_idle_timeout_ms', 700)
    monkeypatch.setattr(settings, 'db_tx_slow_log_seconds', 0)
    started, release, outcome = threading.Event(), threading.Event(), {}
    worker = threading.Thread(target=stalled_handler, args=(started, release, outcome))
    worker.start()
    try:
        assert started.wait(5)
        assert wait_until(lambda: 'idle in transaction' in states(monitor, pool))
        t0 = time.monotonic()
        # O servidor derruba a sessão sozinho, sem ninguém na aplicação agir.
        assert wait_until(lambda: 'idle in transaction' not in states(monitor, pool), timeout=6)
        assert time.monotonic() - t0 < 5
    finally:
        release.set()
        worker.join(10)
    # A classe base varia entre versões do psycopg; o erro específico é o do timeout de ociosidade.
    assert isinstance(outcome.get('error'), (psycopg.errors.IdleInTransactionSessionTimeout, psycopg.OperationalError))
    # A conexão morta é descartada e o pool segue servindo requisições.
    with db.tx() as conn:
        assert conn.execute('select 1 ok').fetchone()['ok'] == 1
    assert wait_until(lambda: pool.get_stats()['pool_available'] == pool.get_stats()['pool_size'])


def test_lock_wait_is_bounded_and_connection_returns_to_pool(pool, monkeypatch):
    monkeypatch.setattr(settings, 'db_tx_slow_log_seconds', 0)
    key = 40100001
    holder_ready, release, outcome = threading.Event(), threading.Event(), {}

    def holder():
        with db.tx() as conn:
            conn.execute('select pg_advisory_xact_lock(%s)', (key,))
            holder_ready.set()
            release.wait(10)

    thread = threading.Thread(target=holder)
    thread.start()
    try:
        assert holder_ready.wait(5)
        t0 = time.monotonic()
        with pytest.raises(psycopg.errors.LockNotAvailable):
            with db.tx(lock_timeout_ms=300) as conn:
                conn.execute('select pg_advisory_xact_lock(%s)', (key,))
        assert time.monotonic() - t0 < 3
    finally:
        release.set()
        thread.join(10)
    assert wait_until(lambda: pool.get_stats()['pool_available'] == pool.get_stats()['pool_size'])


# ------------------------------------------------------------------ pedido cancelado / cliente caiu
def test_cancelled_request_does_not_leave_connection_in_transaction(pool, monitor, monkeypatch):
    """Cancelar o await (cliente desconectou) não interrompe a thread: ela termina e devolve a conexão."""
    monkeypatch.setattr(settings, 'db_tx_slow_log_seconds', 0)
    finished = threading.Event()

    def handler():
        try:
            with db.tx() as conn:
                conn.execute('select pg_sleep(0.6)')
        finally:
            finished.set()

    async def scenario():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(run_in_threadpool(handler), timeout=0.2)   # pedido cancelado no meio
        assert not finished.is_set()   # a thread ainda roda: é o cenário do vazamento em potencial

    asyncio.run(scenario())
    assert finished.wait(5)
    assert wait_until(lambda: 'idle in transaction' not in states(monitor, pool))
    assert wait_until(lambda: pool.get_stats()['pool_available'] == pool.get_stats()['pool_size'])
    with db.tx() as conn:
        assert conn.execute('select 1 ok').fetchone()['ok'] == 1


def test_exception_inside_handler_rolls_back_and_releases(pool, monitor, monkeypatch):
    monkeypatch.setattr(settings, 'db_tx_slow_log_seconds', 0)
    with pytest.raises(RuntimeError):
        with db.tx() as conn:
            conn.execute('select 1')
            raise RuntimeError('cliente caiu')
    assert 'idle in transaction' not in states(monitor, pool)
    assert pool.get_stats()['pool_available'] == pool.get_stats()['pool_size']


# ------------------------------------------------------------------ C4: log da transação aberta
def test_stuck_transaction_is_logged_once_with_handler_and_route_without_personal_data(pool, monkeypatch, caplog):
    monkeypatch.setattr(settings, 'db_tx_slow_log_seconds', 5)
    monkeypatch.setattr(settings, 'db_tx_idle_timeout_ms', 0)
    actor = '11111111-2222-3333-4444-555555555555'
    started, release, outcome = threading.Event(), threading.Event(), {}

    def handler():
        route_var.set('POST /sessions/{sid}/end')
        stalled_handler(started, release, outcome, actor_id=actor)

    worker = threading.Thread(target=handler)
    worker.start()
    try:
        assert started.wait(5)
        with caplog.at_level(logging.WARNING, logger='app.core.db'):
            assert db.scan_open_transactions(now=time.monotonic()) == 0            # ainda recente
            assert db.scan_open_transactions(now=time.monotonic() + 30) == 1       # vencida
            assert db.scan_open_transactions(now=time.monotonic() + 60) == 0       # só uma vez
    finally:
        release.set()
        worker.join(10)
    texts = [r.getMessage() for r in caplog.records if 'Transação' in r.getMessage()]
    assert len(texts) == 1
    assert 'ainda aberta' in texts[0]
    assert 'POST /sessions/{sid}/end' in texts[0]
    assert 'stalled_handler' in texts[0]
    assert actor not in texts[0]
    assert not db._open_txs   # registro limpo ao terminar


def test_slow_transaction_is_logged_with_its_handler(pool, monkeypatch, caplog):
    monkeypatch.setattr(settings, 'db_tx_slow_log_seconds', 1)
    with caplog.at_level(logging.WARNING, logger='app.core.db'):
        with db.tx() as conn:
            conn.execute('select pg_sleep(1.2)')
    # O vigia pode ter logado 'ainda aberta' antes do fim; nos dois casos aparece uma vez, com o handler.
    texts = [r.getMessage() for r in caplog.records if 'Transação' in r.getMessage()]
    assert len(texts) == 1 and 'test_slow_transaction_is_logged_with_its_handler' in texts[0]


# ------------------------------------------------------------------ C3: checkout aninhado
def test_nested_checkout_is_reported_once(pool, monkeypatch, caplog):
    monkeypatch.setattr(settings, 'db_tx_slow_log_seconds', 0)
    with caplog.at_level(logging.WARNING, logger='app.core.db_pool'):
        for _ in range(3):
            with db.tx():
                with pool.connection():   # 2ª conexão com a 1ª na mão
                    pass
    messages = [r.getMessage() for r in caplog.records if 'espera circular' in r.getMessage()]
    assert len(messages) == 1
    # sem aninhamento não há aviso
    caplog.clear()
    db_pool._nested_warned.clear()
    with caplog.at_level(logging.WARNING, logger='app.core.db_pool'):
        with db.tx():
            pass
        with pool.connection():
            pass
    assert not [r for r in caplog.records if 'espera circular' in r.getMessage()]


# ------------------------------------------------------------------ C2: nada de DB no event loop
def test_authentication_lookup_does_not_block_the_event_loop(pool, monkeypatch):
    import httpx
    from app import main
    from app.core.deps import SESSION_COOKIE

    main_thread = threading.get_ident()
    seen = {}

    def slow_principal(token):
        seen['thread'] = threading.get_ident()
        time.sleep(0.6)   # pool esgotado / banco lento
        return None

    monkeypatch.setattr(main, 'load_principal', slow_principal)
    monkeypatch.setattr(main, '_maintenance_status', lambda: {'state': 'inactive'})
    gaps = []

    async def scenario():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url='http://t') as client:
            client.cookies.set(SESSION_COOKIE, 'x' * 40)
            stop = asyncio.Event()

            async def ticker():
                last = time.monotonic()
                while not stop.is_set():
                    await asyncio.sleep(0.02)
                    now = time.monotonic()
                    gaps.append(now - last)
                    last = now

            tick = asyncio.create_task(ticker())
            response = await client.get('/health')
            stop.set()
            await tick
            return response

    response = asyncio.run(scenario())
    assert response.status_code == 200
    assert seen['thread'] != main_thread
    assert max(gaps) < 0.3, f'event loop ficou parado {max(gaps):.2f}s'


def test_mp_webhook_database_work_runs_off_the_event_loop(monkeypatch):
    from app.routers import play

    threads = []

    class FakeTx:
        def __enter__(self):
            threads.append(threading.get_ident())
            return SimpleNamespace(execute=lambda *args, **kw: None)

        def __exit__(self, *exc):
            return False

    from app.services.payment_config import EffectivePaymentConfig
    monkeypatch.setattr(play, 'tx', lambda *a, **kw: FakeTx())
    monkeypatch.setattr(play, 'get_effective_mp_config', lambda conn: EffectivePaymentConfig('test', '', 's', 'nenhuma', 'env'))
    monkeypatch.setattr(play, 'verify_mp_signature', lambda *a, **kw: (True, 1))
    monkeypatch.setattr(play.payments, 'record_webhook', lambda *a, **kw: {'id': 'ev1'})

    class FakeRequest:
        query_params = {'type': 'other', 'data.id': '9'}

        async def stream(self):
            yield b'{"type":"other","data":{"id":"9"}}'

    async def scenario():
        return await play.mp_webhook(FakeRequest(), x_signature='s', x_request_id='r')

    loop_thread = threading.get_ident()
    assert asyncio.run(scenario()) == {'status': 'ignored'}
    assert len(threads) == 3 and loop_thread not in threads   # leitura config + registro + marcação, todos em threads


def test_avatar_upload_database_work_runs_off_the_event_loop(monkeypatch, tmp_path):
    from PIL import Image
    from app.routers import me

    threads = []

    class Conn:
        def execute(self, *a, **kw):
            return self

    class FakeTx:
        def __enter__(self):
            threads.append(threading.get_ident())
            return Conn()

        def __exit__(self, *exc):
            return False

    class FakeUpload:
        def __init__(self, data):
            self.data = data

        async def read(self, size):
            return self.data[:size]

    buffer = BytesIO()
    Image.new('RGB', (8, 8), 'red').save(buffer, format='PNG')
    monkeypatch.setattr(me, 'MEDIA_DIR', tmp_path)
    monkeypatch.setattr(me, 'tx', lambda *a, **kw: FakeTx())
    monkeypatch.setattr(me, 'one', lambda conn, q, params: {'avatar_url': None})
    result = asyncio.run(me.upload_avatar(FakeUpload(buffer.getvalue()), SimpleNamespace(user_id='u1')))
    assert result['avatar_url'].startswith('/api/media/avatars/')
    assert threads and threading.get_ident() not in threads


# ------------------------------------------------------------------ revisão do PR: override explícito e 503
def test_explicit_zero_overrides_idle_timeout_even_above_role_default(dsn, monkeypatch):
    """owner_payouts.dispatch usa tx(idle_timeout_ms=0): sem limite, mesmo com valor de role/sessão."""
    own = ObservedConnectionPool(
        dsn, min_size=1, max_size=1, timeout=3, open=True, name='teste401b',
        kwargs={'row_factory': dict_row, 'autocommit': True, 'prepare_threshold': None,
                'options': '-c idle_in_transaction_session_timeout=300000'})
    monkeypatch.setattr(db, '_pool', own)
    monkeypatch.setattr(settings, 'db_tx_idle_timeout_ms', 300)
    monkeypatch.setattr(settings, 'db_tx_slow_log_seconds', 0)
    try:
        with db.tx(idle_timeout_ms=0) as conn:
            assert conn.execute('show idle_in_transaction_session_timeout').fetchone()['idle_in_transaction_session_timeout'] == '0'
            time.sleep(1.0)   # ocioso bem além do padrão do ambiente (300 ms): não pode ser encerrado
            assert conn.execute('select 1 ok').fetchone()['ok'] == 1
        with db.tx() as conn:   # sem parâmetro vale o padrão do ambiente
            assert conn.execute('show idle_in_transaction_session_timeout').fetchone()['idle_in_transaction_session_timeout'] == '300ms'
    finally:
        own.close()


def test_payout_worker_step_runs_without_idle_timeout():
    import inspect
    from app import worker
    source = inspect.getsource(worker)
    assert 'with tx(idle_timeout_ms=0) as conn:' in source
    assert source.index('with tx(idle_timeout_ms=0) as conn:') < source.index('owner_payouts.dispatch(conn, n)')


@pytest.fixture
def http_client(monkeypatch):
    import httpx
    from app import main

    monkeypatch.setattr(main, '_maintenance_status', lambda: {'state': 'inactive'})
    added = []

    def add(path, fn):
        main.app.add_api_route(path, fn, methods=['GET'])
        added.append(main.app.router.routes[-1])

    async def call(path):
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url='http://t') as client:
            return await client.get(path, headers={'origin': 'http://localhost'})

    yield add, lambda path: asyncio.run(call(path))
    for route in added:
        main.app.router.routes.remove(route)


def test_lock_timeout_returns_503_retry_later_over_http(pool, http_client, monkeypatch):
    add, call = http_client
    monkeypatch.setattr(settings, 'db_tx_slow_log_seconds', 0)
    key = 40100002

    def contended():
        with db.tx(lock_timeout_ms=200) as conn:
            conn.execute('select pg_advisory_xact_lock(%s)', (key,))
        return {'ok': True}

    add('/__t401/contended', contended)
    holder_ready, release = threading.Event(), threading.Event()

    def holder():
        with db.tx() as conn:
            conn.execute('select pg_advisory_xact_lock(%s)', (key,))
            holder_ready.set()
            release.wait(10)

    thread = threading.Thread(target=holder)
    thread.start()
    try:
        assert holder_ready.wait(5)
        response = call('/__t401/contended')
    finally:
        release.set()
        thread.join(10)
    assert response.status_code == 503
    assert response.json()['code'] == 'retry_later'
    assert response.headers['retry-after'] == '1'
    assert 'lock' not in response.text.lower().replace('retry_later', '')   # sem vazar texto do erro
    assert wait_until(lambda: pool.get_stats()['pool_available'] == pool.get_stats()['pool_size'])


@pytest.mark.parametrize('error', [
    psycopg.errors.LockNotAvailable('segredo-interno'),
    psycopg.errors.IdleInTransactionSessionTimeout('segredo-interno'),
    psycopg.errors.QueryCanceled('segredo-interno'),
    psycopg.OperationalError('segredo-interno'),
])
def test_database_busy_errors_map_to_503_retry_later(http_client, error):
    add, call = http_client

    def failing():
        raise error

    add('/__t401/failing', failing)
    response = call('/__t401/failing')
    assert response.status_code == 503
    assert response.json() == {'detail': 'Banco temporariamente ocupado. Tente novamente em instantes.',
                               'code': 'retry_later'}
    assert 'segredo-interno' not in response.text
