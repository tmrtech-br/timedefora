import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from painel import services


def test_api_respondendo_sem_processo_visivel(monkeypatch):
    monkeypatch.setattr(services, 'find_processes', lambda _: [])
    monkeypatch.setattr(services, 'api_watchers', lambda: [])
    monkeypatch.setattr(services, '_http_ok', lambda url: (True, ''))
    monkeypatch.setattr(services, 'observe', lambda *args: {'instavel': False})
    state = services.service_state('api')
    assert state['estado'] == 'rodando'
    assert 'Respondendo' in state['detalhe']


def test_api_sem_processo_e_sem_resposta(monkeypatch):
    monkeypatch.setattr(services, 'find_processes', lambda _: [])
    monkeypatch.setattr(services, 'api_watchers', lambda: [])
    monkeypatch.setattr(services, '_http_ok', lambda url: (False, 'erro'))
    monkeypatch.setattr(services, 'observe', lambda *args: {'instavel': False})
    assert services.service_state('api')['estado'] == 'parado'
