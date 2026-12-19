"""Card 418: a falha do TURN registra o motivo sem vazar chave, token ou resposta."""
from types import SimpleNamespace

import pytest

from app import turn


@pytest.mark.parametrize('response,reason', [
    (SimpleNamespace(status_code=422, json=lambda: {'segredo': 'corpo-externo'}), 'motivo=http_422'),
    (SimpleNamespace(status_code=201, json=lambda: {'segredo': 'corpo-externo'}), 'motivo=resposta_invalida'),
])
def test_turn_failure_logs_fixed_reason_and_ttl(monkeypatch, caplog, response, reason):
    monkeypatch.setattr(turn.settings, 'cloudflare_turn_key_id', 'chave-sintetica')
    monkeypatch.setattr(turn.settings, 'cloudflare_turn_api_token', 'token-sintetico')
    monkeypatch.setattr(turn.httpx, 'post', lambda *args, **kwargs: response)
    assert turn.fetch_servers(ttl=52) is None
    assert reason in caplog.text and 'ttl=52' in caplog.text
    for secret in ('chave-sintetica', 'token-sintetico', 'corpo-externo'):
        assert secret not in caplog.text
