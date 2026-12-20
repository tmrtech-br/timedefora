"""Card 340 fase E: workers ociosos usam intervalo crescente; trabalho/wake voltam ao ritmo normal. Sem banco."""
import threading
import time
from contextvars import copy_context

import pytest

from app.core.idle_backoff import IdleBackoff, enabled
from app.services import ai_assist, settings_store as store


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv('WORKER_IDLE_BACKOFF', raising=False)
    monkeypatch.delenv('WORKER_IDLE_MAX_SECONDS', raising=False)
    monkeypatch.delenv('WORKER_SETTINGS_CACHE_SECONDS', raising=False)


def test_idle_backoff_grows_to_cap_and_resets_with_work():
    b = IdleBackoff(2.0, 6.0)
    assert [b.next_wait(False) for _ in range(4)] == [2.0, 4.0, 6.0, 6.0]
    assert b.next_wait(True) == 2.0
    assert b.next_wait(False) == 2.0   # recomeça da base depois de trabalho


def test_idle_backoff_disabled_by_env_keeps_base(monkeypatch):
    monkeypatch.setenv('WORKER_IDLE_BACKOFF', 'false')
    assert not enabled()
    b = IdleBackoff(3.0, 8.0)
    assert [b.next_wait(False) for _ in range(3)] == [3.0, 3.0, 3.0]


def test_global_ceiling_never_exceeds_worker_cap_or_base(monkeypatch):
    monkeypatch.setenv('WORKER_IDLE_MAX_SECONDS', '100')
    assert IdleBackoff(2.0, 6.0).max_interval == 6.0
    monkeypatch.setenv('WORKER_IDLE_MAX_SECONDS', '0.2')
    assert IdleBackoff(2.0, 6.0).max_interval == 2.0   # nunca abaixo da base
    monkeypatch.setenv('WORKER_IDLE_MAX_SECONDS', 'lixo')
    assert IdleBackoff(2.0, 6.0).max_interval == 6.0


def test_wake_interrupts_idle_wait():
    b = IdleBackoff(5.0, 5.0 * 4)
    event = threading.Event()
    threading.Timer(0.05, event.set).start()
    started = time.monotonic()
    assert b.wait(event, False) is True
    assert time.monotonic() - started < 2


class FakeConn:
    def __init__(self, rows=None):
        self.reads = 0
        self.rows = rows or []

    def execute(self, query, params=None):
        outer = self
        if 'from global_settings where key' in query:
            return type('R', (), {'fetchone': lambda s: {'value': {'c1': 7}}})()
        outer.reads += 1
        return type('R', (), {'fetchall': lambda s: list(outer.rows)})()


def in_worker_context(fn):
    out = []
    def run():
        store.use_worker_settings_cache(10)
        out.append(fn())
    t = threading.Thread(target=run)
    t.start()
    t.join()
    return out[0]


def test_worker_settings_cache_reuses_within_ttl_and_invalidates_on_save():
    conn = FakeConn([{'key': 'sales_paused', 'value': True}])
    def scenario():
        first = store.get_settings(conn)
        second = store.get_settings(conn)
        second['sales_paused'] = 'mutado'          # cópia: não contamina o cache
        third = store.get_settings(conn)
        reads_before = conn.reads
        store.invalidate_settings_snapshots()      # salvar parâmetros neste processo
        store.get_settings(conn)
        return first['sales_paused'], third['sales_paused'], reads_before, conn.reads
    first, third, before, after = in_worker_context(scenario)
    assert first is True and third is True
    assert before == 1 and after == 2


def test_worker_settings_cache_expires_after_ttl(monkeypatch):
    conn = FakeConn([{'key': 'sales_paused', 'value': False}])
    clock = [1000.0]
    monkeypatch.setattr(store.time, 'monotonic', lambda: clock[0])
    def scenario():
        store.get_settings(conn)
        clock[0] += 9
        store.get_settings(conn)
        clock[0] += 2
        store.get_settings(conn)
        return conn.reads
    assert in_worker_context(scenario) == 2


def test_worker_settings_cache_off_with_zero(monkeypatch):
    monkeypatch.setenv('WORKER_SETTINGS_CACHE_SECONDS', '0')
    conn = FakeConn([])
    def scenario():
        store.use_worker_settings_cache()
        store.get_settings(conn)
        store.get_settings(conn)
        return conn.reads
    out = []
    t = threading.Thread(target=lambda: out.append(scenario()))
    t.start(); t.join()
    assert out == [2]


def test_internal_keys_never_served_from_worker_cache():
    conn = FakeConn([{'key': '_operational_active_leases', 'value': {'c1': 1}}, {'key': 'x', 'value': 1}])
    def scenario():
        store.get_settings(conn)                       # preenche o cache
        cached = store.get_settings(conn)
        return '_operational_active_leases' in cached, store.get_internal_setting(conn, '_operational_active_leases')
    in_cache, live = in_worker_context(scenario)
    assert in_cache is False            # chave de exclusão nunca fica no cache temporal
    assert live == {'c1': 7}            # leitura direta (valor atual do banco)


def test_http_threads_are_not_affected_by_worker_cache():
    conn = FakeConn([{'key': 'sales_paused', 'value': True}])
    in_worker_context(lambda: store.get_settings(conn))
    assert store._snapshot.get() is None
    store.get_settings(conn); store.get_settings(conn)
    assert conn.reads == 3   # 1 do worker + 2 diretas


def test_ai_auto_reply_skips_provider_config_when_no_pending_tickets(monkeypatch):
    seen = []
    class Conn:
        def execute(self, query, params=None):
            seen.append(query)
            return type('R', (), {'fetchall': lambda s: [], 'fetchone': lambda s: None})()
    class Ctx:
        def __enter__(self): return Conn()
        def __exit__(self, *a): return False
    monkeypatch.setattr(ai_assist, 'tx', lambda *a, **k: Ctx())
    monkeypatch.setattr(ai_assist, '_flag', lambda conn, key: True)
    monkeypatch.setattr(ai_assist, '_cfg', lambda conn: seen.append('CFG') or {})
    assert ai_assist.auto_reply_pending() == 0
    assert 'CFG' not in seen


def _run_worker_briefly(worker, seconds):
    worker.start()
    time.sleep(seconds)
    worker.request_stop() if hasattr(worker, 'request_stop') else worker.stop()
    worker.join(timeout=3)


def test_diagnostic_worker_backs_off_when_idle_and_wakes_on_new_job(monkeypatch):
    from app import diagnostic_worker as dw
    calls = []
    monkeypatch.setattr(dw, 'process_one', lambda: calls.append(time.monotonic()) or False)
    monkeypatch.setattr(dw, 'IDLE_BASE_INTERVAL', 0.05)
    monkeypatch.setattr(dw, 'IDLE_MAX_INTERVAL', 0.4)
    monkeypatch.setattr(dw, 'use_worker_settings_cache', lambda: None)
    worker = dw.DiagnosticWorker()
    worker.start()
    time.sleep(0.9)
    idle_calls = len(calls)
    assert idle_calls <= 8              # sem backoff seriam ~18 a 0,05 s
    dw.wake_diagnostics()
    time.sleep(0.15)
    assert len(calls) > idle_calls      # fila nova não espera o intervalo ocioso
    worker.stop(); worker.join(timeout=3)


def test_diagnostic_worker_keeps_processing_immediately_while_there_is_work(monkeypatch):
    from app import diagnostic_worker as dw
    queue = [True, True, True, False]
    calls = []
    monkeypatch.setattr(dw, 'process_one', lambda: calls.append(1) or queue.pop(0) if queue else False)
    monkeypatch.setattr(dw, 'IDLE_BASE_INTERVAL', 5.0)
    monkeypatch.setattr(dw, 'use_worker_settings_cache', lambda: None)
    worker = dw.DiagnosticWorker()
    worker.start()
    time.sleep(0.3)
    assert len(calls) == 4              # os três trabalhos seguidos sem esperar 5 s
    worker.stop(); worker.join(timeout=3)


def test_console_status_worker_idle_backoff_and_wake(monkeypatch):
    from app.services import console_reconnect as cr
    calls = []
    monkeypatch.setattr(cr, 'poll_console_sessions', lambda n, stop: calls.append(1) or False)
    monkeypatch.setattr(cr, 'has_recovering_session', lambda: False)
    monkeypatch.setattr(cr, 'POLL_INTERVAL', 0.05)
    monkeypatch.setattr(cr, 'IDLE_MAX_INTERVAL', 0.4)
    monkeypatch.setattr(cr, 'use_worker_settings_cache', lambda: None)
    worker = cr.ConsoleStatusWorker()
    worker.start()
    time.sleep(0.9)
    idle_calls = len(calls)
    assert idle_calls <= 8
    cr.wake_status_worker()
    time.sleep(0.15)
    assert len(calls) > idle_calls
    worker.stop()


def test_console_status_worker_stays_at_base_with_active_sessions(monkeypatch):
    from app.services import console_reconnect as cr
    calls = []
    monkeypatch.setattr(cr, 'poll_console_sessions', lambda n, stop: calls.append(1) or True)
    monkeypatch.setattr(cr, 'has_recovering_session', lambda: False)
    monkeypatch.setattr(cr, 'POLL_INTERVAL', 0.05)
    monkeypatch.setattr(cr, 'IDLE_MAX_INTERVAL', 1.0)
    monkeypatch.setattr(cr, 'use_worker_settings_cache', lambda: None)
    worker = cr.ConsoleStatusWorker()
    worker.start()
    time.sleep(0.5)
    worker.stop()
    assert len(calls) >= 7              # sessão ativa: ritmo normal de 2 s (aqui 0,05 s)


def test_revocation_worker_idle_backoff_and_busy_rate(monkeypatch):
    from app.services import spectator_transport as st
    calls = []
    def flush(**kw):
        calls.append(1)
        st._last_flush['claimed'] = busy[0]
        return 0
    busy = [False]
    monkeypatch.setattr(st, 'flush_revocations', flush)
    monkeypatch.setattr(st, 'IDLE_MAX_INTERVAL', 0.4)
    monkeypatch.setattr('app.services.settings_store.use_worker_settings_cache', lambda *a: None)
    worker = st.RevocationWorker()
    worker.start()
    time.sleep(1.3)
    idle_calls = len(calls)
    assert idle_calls <= 5              # .5, 1, 2... limitado a 0,4: bem abaixo do ritmo fixo de 0,5 s
    st.wake_revocations()
    time.sleep(0.2)
    assert len(calls) > idle_calls
    worker.request_stop(); worker.join(timeout=3)


# ---- revisão: cálculo real de "ocupado", wake do join, console_ref, rollback por env ----

class _Rows:
    def __init__(self, rows): self.rows = rows
    def fetchall(self): return list(self.rows)
    def fetchone(self): return self.rows[0] if self.rows else None


def _fake_poll_env(monkeypatch, cr, *, due_rows, active_exists, pending):
    class Ctx:
        def __enter__(s):
            class C:
                def execute(self, query, params=None):
                    if 'limit 1' in query and "status='active'" in query and 'first_connected_at is not null' in query:
                        return _Rows([{'?column?': 1}] if active_exists else [])
                    return _Rows(due_rows)
            return C()
        def __exit__(s, *a): return False
    monkeypatch.setattr(cr, 'tx', lambda *a, **k: Ctx())
    monkeypatch.setattr(cr, '_apply_completed', lambda: None)
    monkeypatch.setattr(cr, 'resolve_console_outages', lambda n: None)
    monkeypatch.setattr(cr, '_pending', dict(pending))


def test_poll_busy_when_active_session_exists_even_if_none_is_due(monkeypatch):
    from app.services import console_reconnect as cr
    from app.core import timeutil
    _fake_poll_env(monkeypatch, cr, due_rows=[], active_exists=True, pending={})
    assert cr.poll_console_sessions(timeutil.now()) is True    # intervalo base mantido


def test_poll_idle_only_without_sessions_and_pending(monkeypatch):
    from app.services import console_reconnect as cr
    from app.core import timeutil
    _fake_poll_env(monkeypatch, cr, due_rows=[], active_exists=False, pending={})
    assert cr.poll_console_sessions(timeutil.now()) is False   # backoff
    _fake_poll_env(monkeypatch, cr, due_rows=[], active_exists=False, pending={'sid': object()})
    assert cr.poll_console_sessions(timeutil.now()) is True    # sonda em andamento


def test_worker_interval_follows_real_poll_result(monkeypatch):
    """Sem mockar poll_console_sessions: sessão ativa => espera base (2 s); sem sessão => 2, 4, 6."""
    from app.services import console_reconnect as cr
    from app.core import timeutil
    waits = []
    class Ev(threading.Event):
        def wait(self, timeout=None):
            waits.append(timeout)
            return False
    ev = Ev()
    monkeypatch.setattr(cr, '_wake', ev)
    monkeypatch.setattr(cr, 'use_worker_settings_cache', lambda: None)
    for active, expected in ((True, [2.0, 2.0, 2.0]), (False, [2.0, 4.0, 6.0])):
        waits.clear()
        _fake_poll_env(monkeypatch, cr, due_rows=[], active_exists=active, pending={})
        worker = cr.ConsoleStatusWorker()
        calls = []
        real = cr.poll_console_sessions
        def counted(n, stop, real=real, calls=calls, worker=worker):
            calls.append(1)
            if len(calls) == 3:
                worker._stopping.set()
            return real(n, stop)
        monkeypatch.setattr(cr, 'poll_console_sessions', counted)
        worker.run()
        assert waits == expected, (active, waits)
        monkeypatch.setattr(cr, 'poll_console_sessions', real)


def test_rollback_env_keeps_base_interval_in_all_workers(monkeypatch):
    from app import diagnostic_worker as dw
    from app.services import console_reconnect as cr, spectator_transport as st
    monkeypatch.setenv('WORKER_IDLE_BACKOFF', 'false')
    for base, cap in ((cr.POLL_INTERVAL, cr.IDLE_MAX_INTERVAL), (dw.IDLE_BASE_INTERVAL, dw.IDLE_MAX_INTERVAL), (.5, st.IDLE_MAX_INTERVAL)):
        b = IdleBackoff(base, cap)
        assert [b.next_wait(False) for _ in range(4)] == [base] * 4


def test_join_wakes_status_worker_after_session_commit():
    import inspect
    from app.services import sessions
    src = inspect.getsource(sessions.join)
    assert 'wake_status_worker()' in src
    assert src.index('wake_status_worker()') < src.index('adapter = get_adapter(ref.method)')
    assert src.index("ref.settings['require_media']") < src.index('wake_status_worker()')


def test_console_ref_reads_lease_generation_live_in_worker_thread(monkeypatch):
    from app.services import consoles
    conn_queries = []
    class Conn:
        def execute(self, query, params=None):
            conn_queries.append(query)
            if 'from consoles c join platforms' in query:
                return _Rows([])
            if 'from global_settings where key' in query:
                return _Rows([{'value': {'c9': 5}}])
            return _Rows([{'key': 'sales_paused', 'value': False}])
    def scenario():
        store.use_worker_settings_cache(10)
        conn = Conn()
        consoles.console_ref(conn, 'c9')           # preenche o cache temporal
        ref = consoles.console_ref(conn, 'c9')
        return ref.settings.get('central_exclusion_generation')
    out = []
    t = threading.Thread(target=lambda: out.append(scenario())); t.start(); t.join()
    assert out == [5]                                         # valor vivo, nunca do cache
    assert sum('from global_settings where key' in q for q in conn_queries) == 2
    assert sum(q.strip().startswith('select key, value') for q in conn_queries) == 1
