"""Card 485: menos idas ao banco sem enfraquecer a trava do ciclo nem esconder erros do worker."""
import logging

import pytest

from app import worker
from app.core.db import get_pool, table_exists, tx
from app.services import preparation


def _kill(pid):
    with get_pool().connection() as other:
        other.execute('select pg_terminate_backend(%s)', (pid,))


def _lock_is_free() -> bool:
    with get_pool().connection() as conn:
        free = conn.execute('select pg_try_advisory_lock(%s) ok', (worker.LOCK_KEY,)).fetchone()['ok']
        if free:
            conn.execute('select pg_advisory_unlock(%s)', (worker.LOCK_KEY,))
    return free


def test_etapa_que_derruba_a_propria_conexao_nao_solta_a_trava_nem_aborta_o_ciclo(world, monkeypatch):
    lock_free, refunds = [], []

    def killing_step(conn, n):
        try:
            conn.execute('select pg_terminate_backend(pg_backend_pid())')
        finally:
            lock_free.append(_lock_is_free())

    monkeypatch.setattr(worker.forced_end, 'end_due', killing_step)
    monkeypatch.setattr(worker.payments, 'dispatch_refunds', lambda *a, **k: refunds.append(1))
    out = worker.tick()
    assert out['end_refunded_sessions_error'] is True
    assert lock_free == [False] and refunds == [1]


def test_perder_a_conexao_da_trava_nao_aborta_o_ciclo(world, monkeypatch, caplog):
    refunds = []

    def killing_step(conn, n):
        _kill(conn.execute("select pid from pg_locks where locktype='advisory' and objid=%s and granted "
                           "and database=(select oid from pg_database where datname=current_database())",
                           (worker.LOCK_KEY,)).fetchone()['pid'])
        return 0

    monkeypatch.setattr(worker.forced_end, 'end_due', killing_step)
    monkeypatch.setattr(worker.payments, 'dispatch_refunds', lambda *a, **k: refunds.append(1))
    worker.tick()
    assert refunds == [1]
    assert any('worker.lock_lost' in r.getMessage() for r in caplog.records)


@pytest.fixture
def slow_ticks(caplog):
    worker.reset_step_metrics()
    caplog.set_level(logging.DEBUG, logger='locaplay.worker')
    yield lambda: [r for r in caplog.records if 'worker.tick_slow' in r.getMessage() and r.levelno >= logging.WARNING]
    worker.reset_step_metrics()


def test_tick_lento_sem_erro_avisa_uma_vez_por_janela(slow_ticks):
    for _ in range(3):
        worker._log_slow_tick(6500.0, 26, 0, 'x')
    assert len(slow_ticks()) == 1
    worker._log_slow_tick(worker.SLOW_TICK_ALERT_MS, 26, 0, 'x')
    assert len(slow_ticks()) == 2 and 'suppressed=2' in slow_ticks()[1].getMessage()


def test_tick_lento_com_erro_sempre_avisa(slow_ticks):
    for _ in range(3):
        worker._log_slow_tick(6500.0, 26, 1, 'x')
    assert len(slow_ticks()) == 3


@pytest.mark.parametrize('claim, recoveries', [('ready', 1), ('pending', 2), ('failed', 2)])
def test_ensure_now_so_repete_a_recuperacao_quando_o_preparo_nao_esta_pronto(world, monkeypatch, claim, recoveries):
    from app.services import operational_leases
    calls = []
    monkeypatch.setattr(operational_leases, 'recover_preparations', lambda *a, **k: calls.append(1))
    monkeypatch.setattr(operational_leases, 'recover_orphans', lambda *a, **k: None)
    monkeypatch.setattr(preparation, '_claim', lambda *a: claim)
    with tx() as conn:
        rid = conn.execute('select gen_random_uuid() id').fetchone()['id']
    monkeypatch.setattr(preparation, 'tx', _with_hint(world['console']['id']))
    assert preparation.ensure_now(rid) == claim
    assert len(calls) == recoveries


def _with_hint(console_id):
    from contextlib import contextmanager

    class Conn:
        def execute(self, *args):
            return self

        def fetchone(self):
            return {'console_id': console_id}

    @contextmanager
    def fake():
        yield Conn()
    return fake


def test_existencia_de_tabela_consultada_uma_vez_por_conexao():
    class Conn:
        pass

    conn, probes = Conn(), []
    probe = lambda found: lambda: probes.append(1) or found      # noqa: E731
    assert table_exists(conn, 'a', probe(False)) is False
    assert table_exists(conn, 'a', probe(True)) is True          # ausência não é guardada
    assert table_exists(conn, 'a', probe(True)) is True
    assert len(probes) == 2
