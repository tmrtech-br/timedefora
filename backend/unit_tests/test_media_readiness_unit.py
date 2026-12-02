"""Contrato de mídia novo e compatibilidade com o agente anterior (sem hardware)."""
from unittest.mock import Mock

import pytest

from app.gamebridge import AdapterError
from app.gamebridge.agent_client import DirectRemotePlayAdapter
from app.gamebridge.contract import ConsoleRef


@pytest.mark.parametrize('proof,live,allowed', [
    (True, True, True), (True, False, False), (True, None, False),
    (False, True, False), ('true', True, False),
])
def test_prepare_needs_current_media_from_capable_agent(monkeypatch, proof, live, allowed):
    adapter = DirectRemotePlayAdapter()
    ref = ConsoleRef('qa', 'PS4', 'remote_play_direct', settings={})
    def call(ref, action, *args):
        if action == 'console/prepare':
            return {'ok': True, 'data': {'media_readiness_v1': proof}}
        assert action == 'stream/status'
        # None representa reinício/estado sem prova, apesar do sucesso antigo.
        return {'ok': live is True, 'data': {'media_readiness_v1': live}}
    monkeypatch.setattr(adapter, '_call', call)
    if allowed:
        assert adapter.prepare_console(ref, {'slug': 'a'}).ok
    else:
        with pytest.raises(AdapterError, match='rede/IP'):
            adapter.prepare_console(ref, {'slug': 'a'})


def test_old_agent_without_capability_keeps_prepare_protocol(monkeypatch):
    adapter = DirectRemotePlayAdapter()
    ref = ConsoleRef('qa', 'PS4', 'remote_play_direct', settings={})
    call = Mock(return_value={'ok': True, 'data': {}})
    monkeypatch.setattr(adapter, '_call', call)
    assert adapter.prepare_console(ref, {'slug': 'a'}).ok
    assert call.call_count == 1


def test_old_agent_successful_start_still_works(monkeypatch):
    adapter = DirectRemotePlayAdapter()
    ref = ConsoleRef('qa', 'PS4', 'remote_play_direct', settings={})
    call = Mock(return_value={'ok': True, 'data': {}})
    monkeypatch.setattr(adapter, '_call', call)
    assert adapter.start_stream(ref, 'session').ok
    assert call.call_count == 1


def test_first_access_explicitly_revalidates_media_on_lost_response_retry(monkeypatch):
    adapter = DirectRemotePlayAdapter()
    ref = ConsoleRef('qa', 'PS4', 'remote_play_direct', settings={'require_media': True})
    call = Mock(return_value={'ok': True, 'data': {}})
    monkeypatch.setattr(adapter, '_call', call)
    assert adapter.start_stream(ref, 'session').ok
    assert call.call_args.args[2] == {'session_id': 'session', 'require_media': True}
