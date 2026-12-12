"""Contrato protegido: testes HTTP com dublês, sem API ou banco."""
import httpx
from app.core import endpoint_http
import pytest
from app.gamebridge.agent_client import DirectRemotePlayAdapter
from app.gamebridge.contract import AdapterError, ConsoleRef


def ref(protected=True):
    return ConsoleRef('qa1', 'PS4', 'remote_play_direct', agent_endpoint='https://agent.invalid', agent_token='synthetic',
                      settings={'protected_identity': protected, 'expected_account_id': '42'})


@pytest.mark.parametrize('payload', [{}, {'capabilities': []}, {'capabilities': ['other']}])
def test_old_agent_never_receives_protected_command(monkeypatch, payload):
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **k: httpx.Response(200, json=payload))
    calls = []
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **k: calls.append(k) or httpx.Response(200, json={'ok': True}))
    with pytest.raises(AdapterError):
        DirectRemotePlayAdapter().connect(ref())
    assert calls == []


def test_new_agent_receives_expected_identity(monkeypatch):
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **k: httpx.Response(200, json={'capabilities': ['strict_pairing_v1']}))
    sent = []
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **k: sent.append(k['json']) or httpx.Response(200, json={'ok': True}))
    DirectRemotePlayAdapter().connect(ref())
    assert sent[0]['target']['protected_identity'] is True
    assert sent[0]['target']['expected_account_id'] == '42'


def test_off_does_not_probe_agent_or_change_target(monkeypatch):
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **k: pytest.fail('sondagem extra no modo legado'))
    sent = []
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **k: sent.append(k['json']) or httpx.Response(200, json={'ok': True}))
    DirectRemotePlayAdapter().connect(ref(False))
    assert 'protected_identity' not in sent[0]['target']
    assert 'expected_account_id' not in sent[0]['target']
