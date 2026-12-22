"""Card 485: menos idas ao banco e uma conexão por ciclo, sem esconder erros do worker."""
import logging
import threading

import pytest

from app import worker
from app.core import db
from app.core.db import get_pool, table_exists, tx
from app.core.db_pool import held_connections
from app.services import preparation


def test_tx_reutiliza_a_conexao_compartilhada_quando_ociosa():
    with db.shared_connection() as held:
        with tx() as conn:
            assert conn is held and held_connections.get() == 1
            with tx() as nested:                     # já em transação: precisa de outra
                assert nested is not held
        with tx() as conn:
            assert conn is held
        seen = []

        def other():
            with tx() as conn:
                seen.append(conn is held)

        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
        assert seen == [False]
    assert held_connections.get() == 0


def test_etapas_do_worker_nao_pegam_segunda_conexao(monkeypatch):
    with worker._tick_lock() as acquired:
        assert acquired
        before = get_pool().get_stats().get('requests_num', 0)
        with tx() as conn:
            assert conn.execute('select 1 x').fetchone()['x'] == 1
        assert get_pool().get_stats().get('requests_num', 0) == before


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
