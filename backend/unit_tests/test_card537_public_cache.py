"""Card 537: cache curto, só para dado igual para todos."""
import threading
import time

import pytest

from app.core import public_cache


@pytest.fixture(autouse=True)
def _ttl(monkeypatch):
    monkeypatch.setenv('PUBLIC_CACHE_TTL_SECONDS', '10')
    public_cache.clear()
    yield
    public_cache.clear()


def _run(n, target):
    threads = [threading.Thread(target=target) for _ in range(n)]
    for t in threads:
        t.start()
    return threads


def test_cached_recarrega_uma_vez_com_pedidos_simultaneos():
    calls, results, release = [], [], threading.Event()

    def loader():
        calls.append(1)
        release.wait(5)
        return 'valor'

    threads = _run(20, lambda: results.append(public_cache.cached('k', loader)))
    time.sleep(0.2)
    release.set()
    for t in threads:
        t.join(5)
    assert len(calls) == 1 and results == ['valor'] * 20


def test_cached_expira_e_ttl_zero_desliga(monkeypatch):
    values = iter(range(10))
    load = lambda: next(values)
    clock = [1000.0]
    monkeypatch.setattr(public_cache.time, 'monotonic', lambda: clock[0])
    assert public_cache.cached('k', load) == 0
    clock[0] += 9
    assert public_cache.cached('k', load) == 0
    clock[0] += 2
    assert public_cache.cached('k', load) == 1
    monkeypatch.setenv('PUBLIC_CACHE_TTL_SECONDS', '0')
    assert public_cache.cached('k', load) == 2
    assert public_cache.cached('k', load) == 3


def test_cached_nao_guarda_erro():
    with pytest.raises(RuntimeError):
        public_cache.cached('k', lambda: (_ for _ in ()).throw(RuntimeError('banco')))
    assert public_cache.cached('k', lambda: 'ok') == 'ok'


def test_chaves_do_balde_publico_sao_limitadas():
    for i in range(100):
        public_cache.cached(('games', f'dono{i}'), lambda: i, bucket='owner')
    assert len(public_cache._entries['owner']) <= public_cache._MAX_ENTRIES['owner']


def test_se_a_recarga_falha_quem_esperava_nao_faz_fila():
    """Banco fora: cada leitura demora até estourar. Em série, as threads da API ficariam presas por minutos."""
    release, running, peak, lock = threading.Event(), [0], [0], threading.Lock()
    both = threading.Barrier(9, timeout=5)  # os 9 que esperavam precisam estar lendo ao mesmo tempo
    calls, errors = [], []

    def loader():
        with lock:
            calls.append(1)
            first = len(calls) == 1
        if first:
            release.wait(5)
        else:
            both.wait()
        raise RuntimeError('banco')

    def ask():
        try:
            public_cache.cached('k', loader)
        except Exception as exc:  # noqa: BLE001
            errors.append(type(exc).__name__)

    threads = _run(10, ask)
    time.sleep(0.2)
    release.set()
    for t in threads:
        t.join(15)
    assert errors == ['RuntimeError'] * 10


def test_recarga_travada_nao_segura_quem_espera(monkeypatch):
    monkeypatch.setattr(public_cache, '_MAX_WAIT', 0.1)
    release, started, results = threading.Event(), threading.Event(), []

    def travado():
        started.set()
        release.wait(5)
        return 'lento'

    leader = _run(1, lambda: public_cache.cached('k', travado))
    assert started.wait(5)
    follower = _run(1, lambda: results.append(public_cache.cached('k', lambda: 'proprio')))
    follower[0].join(2)
    release.set()
    leader[0].join(5)
    assert results == ['proprio']
