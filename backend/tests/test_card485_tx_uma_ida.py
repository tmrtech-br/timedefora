"""Card 485 (A): BEGIN e set_config vão na mesma ida, sem mudar a semântica da transação."""
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app.config import settings
from app.core.db import after_commit, close_pool, get_pool, tx
from app.core.errors import AppError

from conftest import TEST_DB

SETTINGS_SQL = """select pg_backend_pid() as pid, coalesce(current_setting('app.actor_id', true), '') as actor,
                  current_setting('lock_timeout') as lock, current_setting('idle_in_transaction_session_timeout') as idle,
                  current_setting('transaction_isolation') as isolation, current_setting('search_path') as path"""


@contextmanager
def _pool_of(monkeypatch, size=1, url=None):
    """Pool novo com exatamente `size` conexões: com 1, a mesma atende todas as transações."""
    close_pool()
    monkeypatch.setattr(settings, 'database_url', url or TEST_DB)
    pool = get_pool()
    pool.resize(size, size)   # get_pool() não aceita menos de 2 pela configuração
    pool.wait()
    try:
        yield
    finally:
        close_pool()


def _outside():
    """Estado da conexão do pool fora de tx(), em autocommit."""
    with get_pool().connection() as conn:
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        assert conn.info.pipeline_status == psycopg.pq.PipelineStatus.OFF
        return conn.execute(SETTINGS_SQL).fetchone()


class _Proxy:
    """Repassa TCP ao PostgreSQL e conta idas: cada envio do cliente depois de uma resposta do servidor."""

    def __init__(self, host, port):
        self.target, self.trips, self._last = (host, port), 0, 'server'
        self._lock = threading.Lock()
        self._listener = socket.create_server(('127.0.0.1', 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            server = socket.create_connection(self.target)
            for source, sink, side in ((client, server, 'client'), (server, client, 'server')):
                threading.Thread(target=self._pipe, args=(source, sink, side), daemon=True).start()

    def _pipe(self, source, sink, side):
        try:
            while data := source.recv(65536):
                with self._lock:
                    self.trips += side == 'client' and self._last == 'server'
                    self._last = side
                sink.sendall(data)
        except OSError:
            pass
        finally:
            sink.close()

    def close(self):
        self._listener.close()


def test_transacao_vazia_custa_duas_idas(monkeypatch):
    info = conninfo_to_dict(TEST_DB)
    if str(info.get('host', '')).startswith('/') or not info.get('host'):
        host, port = '127.0.0.1', int(info.get('port') or 5432)
    else:
        host, port = info['host'], int(info.get('port') or 5432)
    proxy = _Proxy(host, port)
    url = make_conninfo(TEST_DB, host='127.0.0.1', port=proxy.port, sslmode='disable', gssencmode='disable')
    try:
        with _pool_of(monkeypatch, url=url):
            with tx():
                pass
            time.sleep(0.2)
            before = proxy.trips
            with tx():
                pass
            assert proxy.trips - before == 2   # BEGIN + set_config; COMMIT (antes eram 3)
    finally:
        proxy.close()


def test_valores_valem_so_na_transacao_e_nao_vazam_na_mesma_conexao(monkeypatch):
    with _pool_of(monkeypatch):
        base = _outside()
        with tx('ator-1', idle_timeout_ms=4321, lock_timeout_ms=1234) as conn:
            inside = conn.execute(SETTINGS_SQL).fetchone()
            assert conn.info.transaction_status == psycopg.pq.TransactionStatus.INTRANS
            assert conn.info.pipeline_status == psycopg.pq.PipelineStatus.OFF
        assert (inside['actor'], inside['lock'], inside['idle']) == ('ator-1', '1234ms', '4321ms')
        assert inside['isolation'] == 'read committed' and inside['path'] == base['path']
        after = _outside()
        assert after == {**base, 'actor': ''} and after['pid'] == inside['pid']
        with tx() as conn:
            assert conn.execute(SETTINGS_SQL).fetchone()['actor'] == ''


@pytest.fixture
def table():
    with psycopg.connect(TEST_DB, autocommit=True) as c:
        c.execute('create table public._card485 (n int primary key)')
    yield
    with psycopg.connect(TEST_DB, autocommit=True) as c:
        c.execute('drop table public._card485')


def _rows():
    with psycopg.connect(TEST_DB, autocommit=True) as c:
        return [n for n, in c.execute('select n from public._card485 order by n').fetchall()]


@pytest.mark.parametrize('failure', ['python', 'sql'])
def test_erro_no_meio_faz_rollback_e_nao_roda_pos_commit(monkeypatch, table, failure):
    ran = []
    with _pool_of(monkeypatch):
        with pytest.raises((ZeroDivisionError, psycopg.errors.UniqueViolation)):
            with tx() as conn:
                pid = conn.execute(SETTINGS_SQL).fetchone()['pid']
                conn.execute('insert into _card485 values (1)')
                after_commit(conn, lambda: ran.append(1))
                if failure == 'python':
                    1 / 0
                conn.execute('insert into _card485 values (1)')
        assert _rows() == [] and ran == []
        with tx() as conn:
            assert conn.execute(SETTINGS_SQL).fetchone()['pid'] == pid
            conn.execute('insert into _card485 values (2)')
            after_commit(conn, lambda: ran.append(2))
        assert _rows() == [2] and ran == [2]


def test_savepoint_aninhado_e_rollback_explicito(monkeypatch, table):
    with _pool_of(monkeypatch):
        with tx() as conn:
            conn.execute('insert into _card485 values (1)')
            with pytest.raises(psycopg.errors.UniqueViolation):
                with conn.transaction():
                    conn.execute('insert into _card485 values (1)')
            conn.execute('insert into _card485 values (2)')
        assert _rows() == [1, 2]
        with tx() as conn:
            conn.execute('insert into _card485 values (3)')
            raise psycopg.Rollback()
        assert _rows() == [1, 2]
        with pytest.raises(psycopg.ProgrammingError):
            with tx() as conn:
                conn.commit()


@pytest.mark.parametrize(('kwargs', 'error'), [
    ({'idle_timeout_ms': -5}, psycopg.errors.InvalidParameterValue),
    ({'actor_id': 'a\x00b'}, AppError),
    ({'actor_id': '\udcff'}, AppError),
], ids=['set_config', 'nul', 'surrogate'])
def test_falha_na_abertura_desfaz_e_a_conexao_continua_boa(monkeypatch, kwargs, error):
    with _pool_of(monkeypatch):
        pid = _outside()['pid']
        with pytest.raises(error):
            with tx(**kwargs):
                pytest.fail('o corpo não pode rodar')
        assert _outside()['pid'] == pid


def test_espera_da_barreira_cancelada_nao_deixa_transacao_aberta(monkeypatch):
    with _pool_of(monkeypatch):
        with psycopg.connect(TEST_DB) as holder:
            holder.execute('select pg_advisory_xact_lock(1052026)')
            with get_pool().connection() as conn:
                conn.execute("set statement_timeout='300ms'")
            with pytest.raises(psycopg.errors.QueryCanceled):
                with tx():
                    pytest.fail('a barreira exclusiva de outro deve segurar a abertura')
            with get_pool().connection() as conn:
                conn.execute('reset statement_timeout')
        assert _outside()['actor'] == ''
        with tx() as conn:
            conn.execute('select 1')


def test_conexao_derrubada_falha_sem_travar_e_o_pool_se_recupera(monkeypatch):
    with _pool_of(monkeypatch):
        pid = _outside()['pid']
        with psycopg.connect(TEST_DB, autocommit=True) as c:
            c.execute('select pg_terminate_backend(%s, 5000)', (pid,))
        with pytest.raises(psycopg.OperationalError):
            with tx():
                pytest.fail('o corpo não pode rodar')
        with tx() as conn:
            assert conn.execute(SETTINGS_SQL).fetchone()['pid'] != pid


def test_concorrencia_no_pool_mantem_cada_transacao_com_seus_valores(monkeypatch, table):
    def work(n):
        try:
            with tx(f'ator-{n}', lock_timeout_ms=1000 + n) as conn:
                first = conn.execute(SETTINGS_SQL).fetchone()
                conn.execute('insert into _card485 values (%s)', (n,))
                time.sleep(0.005)
                assert conn.execute(SETTINGS_SQL).fetchone() == first
                assert first['actor'] == f'ator-{n}'
                if n % 3 == 0:
                    raise ZeroDivisionError
        except ZeroDivisionError:
            pass

    with _pool_of(monkeypatch, 4):
        with ThreadPoolExecutor(12) as executor:
            list(executor.map(work, range(60)))
        assert _outside()['actor'] == ''
    assert _rows() == [n for n in range(60) if n % 3]


def test_barreira_exclusiva_continua_esperando_as_compartilhadas(monkeypatch):
    entered = threading.Event()

    def exclusive():
        with tx(exclusive_lifecycle=True):
            entered.set()

    with _pool_of(monkeypatch, 4):
        with tx():
            worker = threading.Thread(target=exclusive)
            worker.start()
            assert not entered.wait(0.5)
        worker.join(10)
        assert entered.is_set()
