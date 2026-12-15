"""#351: resolução regional simulada, sem Sony, banco ou console real."""
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.services import psapp_inventory as inventory, title_catalog as catalog


@pytest.fixture(autouse=True)
def caches():
    catalog.clear_metadata_cache()
    yield
    catalog.clear_metadata_cache()


@pytest.mark.parametrize('code,locale', [
    ('PPSA00001', 'BR/pt'), ('PPSA00002', 'US/en'),
    ('CUSA00003', 'GB/en'), ('PPSA00004_00', 'JP/ja'),
])
def test_nome_por_regiao_e_formato(code, locale):
    calls = []

    def request(method, url, headers, data):
        calls.append(url)
        return (200, {'name': 'Jogo simulado'}, {}) if f'/{locale}/' in url else (404, {}, {})

    result = catalog.resolve_title_by_code(code, request=request)
    assert result and result['name'] == 'Jogo simulado'
    assert result['code'] == code.split('_')[0]
    assert '/BR/pt/' in calls[0]
    assert len(calls) <= len(catalog.SONY_STORE_LOCALES)


def test_nao_usa_nome_de_outro_codigo_em_links():
    assert catalog._parse_sony_store_container({
        'links': [{'id': 'UP0000-PPSA99999_00', 'name': 'Outro jogo'}],
    }, 'PPSA00001') is None


def test_formato_invalido_em_uma_regiao_nao_impede_proxima():
    def request(method, url, headers, data):
        return (200, [], {}) if '/BR/pt/' in url else (200, {'name': 'Jogo americano'}, {})
    assert catalog.resolve_title_by_code('PPSA00001', request=request)['name'] == 'Jogo americano'


@pytest.mark.parametrize('owner', [False, True])
def test_listagem_resolve_quatro_nomes_fora_da_transacao(monkeypatch, owner):
    active = False

    @contextmanager
    def tx(*args):
        nonlocal active
        active = True
        yield object()
        active = False

    monkeypatch.setattr(inventory, 'tx', tx)
    monkeypatch.setattr(inventory, '_authorize', lambda *args: None)
    monkeypatch.setattr(inventory, 'one', lambda *args: {'ok': True})
    monkeypatch.setattr(inventory, '_read', lambda *args, **kwargs: {
        'result': 'success', 'games': [],
        'pending': [{'code': f'PPSA0000{i}', 'reason': 'unknown'} for i in range(1, 5)],
    })
    monkeypatch.setenv('TITLE_CODE_LOOKUP_ENABLED', 'true')

    def request(*args):
        assert not active, 'Rede não pode manter a transação aberta'
        return 200, {'name': 'Jogo simulado'}, {}

    monkeypatch.setattr(catalog, '_request', request)
    futures = []
    schedule = catalog.schedule_title_code_lookup

    def collect(code):
        future = schedule(code)
        if future is not None:
            futures.append(future)
        return future

    monkeypatch.setattr(catalog, 'schedule_title_code_lookup', collect)
    first = inventory.games(SimpleNamespace(user_id='owner'), 'account', 'console', owner_scope=owner)
    assert [p['code'] for p in first['pending']] == [f'PPSA0000{i}' for i in range(1, 5)]
    for future in futures:
        future.result(timeout=3)
    result = inventory.games(SimpleNamespace(user_id='owner'), 'account', 'console', owner_scope=owner)
    assert [p['name'] for p in result['pending']] == ['Jogo simulado'] * 4


def test_lista_preserva_codigo_quando_nome_indisponivel():
    pending = [{'code': 'PPSA00001', 'reason': 'unknown'}]
    assert inventory.enrich_pending_external(pending, resolver=lambda code: None) == pending


def test_regioes_compartilham_orcamento_de_tempo(monkeypatch):
    now = [0.0]
    timeouts = []
    monkeypatch.setattr(catalog.time, 'monotonic', lambda: now[0])

    def http(*args, timeout):
        timeouts.append(timeout)
        now[0] += 1.5
        return 404, {}, {}

    monkeypatch.setattr(catalog, '_http_call', http)
    assert catalog._lookup_sony_store_code('PPSA00001') is None
    assert timeouts == [2.0, 0.5]


@pytest.mark.parametrize('status', [429, 503])
def test_limite_ou_indisponibilidade_nao_dispara_outras_regioes(status):
    calls = []

    def request(*args):
        calls.append(args)
        return status, {}, {}

    assert catalog._lookup_sony_store_code('PPSA00001', request=request) is None
    assert len(calls) == 1


def test_cache_negativo_dura_trinta_minutos_sem_nova_varredura(monkeypatch):
    monkeypatch.delenv('IGDB_CLIENT_ID', raising=False)
    monkeypatch.delenv('IGDB_CLIENT_SECRET', raising=False)
    now = [0.0]
    calls = []

    def request(*args):
        calls.append(args)
        return 404, {}, {}

    assert catalog.resolve_title_by_code('PPSA77777', request=request, clock=lambda: now[0]) is None
    assert len(calls) == len(catalog.SONY_STORE_LOCALES)
    now[0] = 1799.0
    assert catalog.resolve_title_by_code('PPSA77777', request=request, clock=lambda: now[0]) is None
    assert len(calls) == len(catalog.SONY_STORE_LOCALES)
    now[0] = 1801.0
    assert catalog.resolve_title_by_code('PPSA77777', request=request, clock=lambda: now[0]) is None
    assert len(calls) == 2 * len(catalog.SONY_STORE_LOCALES)


def test_fila_background_limitada_deduplica_e_libera_vagas(monkeypatch):
    from concurrent.futures import Future

    futures = []

    def submit(*args):
        future = Future()
        futures.append(future)
        return future

    monkeypatch.setenv('TITLE_CODE_LOOKUP_ENABLED', 'true')
    monkeypatch.setattr(catalog, '_code_executor', SimpleNamespace(submit=submit))
    try:
        first = catalog.schedule_title_code_lookup('PPSA00001_00')
        assert catalog.schedule_title_code_lookup('ppsa00001') is first
        for i in range(2, catalog.CODE_BACKGROUND_MAX + 1):
            assert catalog.schedule_title_code_lookup(f'PPSA{i:05}') is not None
        assert len(futures) == catalog.CODE_BACKGROUND_MAX
        assert catalog.schedule_title_code_lookup('PPSA99999') is None
        first.set_result(None)
        assert catalog.schedule_title_code_lookup('PPSA99999') is not None
    finally:
        for future in futures:
            future.cancel()


def test_listagem_agenda_no_maximo_quatro_codigos(monkeypatch):
    @contextmanager
    def tx(*args):
        yield object()

    monkeypatch.setattr(inventory, 'tx', tx)
    monkeypatch.setattr(inventory, '_authorize', lambda *args: None)
    monkeypatch.setattr(inventory, '_read', lambda *args, **kwargs: {
        'result': 'success', 'games': [],
        'pending': [{'code': f'PPSA{i:05}', 'reason': 'unknown'} for i in range(1, 21)],
    })
    calls = []
    monkeypatch.setattr(catalog, 'schedule_title_code_lookup', lambda code: calls.append(code) or object())
    result = inventory.games(SimpleNamespace(user_id='owner'), 'a', 'c')
    assert calls == [f'PPSA{i:05}' for i in range(1, 5)]
    assert len(result['pending']) == 20
    assert result['metadata_pending'] is True


def test_background_executa_no_maximo_duas_consultas_simultaneas(monkeypatch):
    from threading import Event, Lock

    started, release = Event(), Event()
    calls, futures = [], []
    lock = Lock()
    monkeypatch.setenv('TITLE_CODE_LOOKUP_ENABLED', 'true')

    def request(*args):
        with lock:
            calls.append(args)
            if len(calls) == 2:
                started.set()
        assert release.wait(timeout=5)
        return 200, {'name': 'Jogo simulado'}, {}

    monkeypatch.setattr(catalog, '_request', request)
    try:
        futures = [catalog.schedule_title_code_lookup(f'PPSA{i:05}') for i in range(1, 5)]
        assert started.wait(timeout=2)
        assert len(calls) == 2
        assert catalog.schedule_title_code_lookup('PPSA00001') is futures[0]
    finally:
        release.set()
        for future in futures:
            assert future.result(timeout=3)['name'] == 'Jogo simulado'
    assert len(calls) == 4
