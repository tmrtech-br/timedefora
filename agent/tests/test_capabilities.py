"""Anúncio real do agente e contrato com o adaptador do PR #61 (F3B)."""
import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from consoleagent import VERSION
from consoleagent.config import AgentConfig
from consoleagent.server import create_app


def agent_client(guard):
    cfg = AgentConfig('http://127.0.0.1:8000', 'test-heartbeat', 'test-command',
                      screen_guard_enabled=guard,
                      consoles={'qa': {'protected_identity': True,
                                       'qa_console_id': 'qa', 'mac': '001122334455'}})
    return TestClient(create_app(cfg))


@pytest.mark.parametrize('guard,capabilities', [
    (False, ['strict_pairing_v1', 'ps5_psn_v1', 'ps5_cloud_v1', 'operational_lease_v1', 'diagnostic_cleanup_v1', 'idle_cleanup_v1', 'preparation_cleanup_v1', 'preparation_cleanup_receipt_v2', 'preparation_cleanup_unleased_v1', 'cloud_suspension_v1', 'media_readiness_v1', 'spectator_turn_v1', 'linked_game_recognition_v1', 'direct_probe_v1', 'preparation_budget_v1', 'preparation_stage_v1']),
    (True, ['strict_pairing_v1', 'ps5_psn_v1', 'ps5_cloud_v1', 'operational_lease_v1', 'diagnostic_cleanup_v1', 'idle_cleanup_v1', 'preparation_cleanup_v1', 'preparation_cleanup_receipt_v2', 'preparation_cleanup_unleased_v1', 'cloud_suspension_v1', 'media_readiness_v1', 'spectator_turn_v1', 'linked_game_recognition_v1', 'direct_probe_v1', 'preparation_budget_v1', 'preparation_stage_v1', 'screen_guard']),
])
def test_root_capabilities_follow_local_config(guard, capabilities):
    with agent_client(guard) as client:
        response = client.get('/')
    assert response.status_code == 200
    assert response.json() == {
        'service': 'LocaPlay ConsoleAgent', 'version': VERSION,
        'capabilities': capabilities,
    }


@pytest.mark.parametrize('bench_enabled', [False, True])
def test_ps5_psn_contract_is_announced_independently_of_bench(bench_enabled):
    cfg = AgentConfig('offline', 'test-heartbeat', 'test-command',
                      ps5_psn_native_enabled=bench_enabled)
    with TestClient(create_app(cfg)) as client:
        assert 'ps5_psn_v1' in client.get('/').json()['capabilities']
        response = client.post('/v1/consoles/qa/connect',
            headers={'Authorization': 'Bearer test-command'},
            json={'method': 'remote_play_native', 'target': {
                'route': 'internet_psn', 'platform_code': 'PS5',
                'psn_account_id': 'synthetic-account', 'psn_device_uid': 'ab' * 32,
            }})
    # O anúncio não autoriza destinos nem altera as guardas do protótipo.
    assert response.status_code == (422 if bench_enabled else 501)
    assert response.json()['code'] == (
        'ps5_association_required' if bench_enabled else 'psn_transport_pending')


@pytest.mark.parametrize('explicit_backend', [False, True])
def test_f3b_adapter_missing_checkout(monkeypatch, tmp_path, explicit_backend):
    # Isola a descoberta do checkout sem depender dos worktrees da máquina.
    monkeypatch.setattr(sys.modules[__name__], '__file__',
                        str(tmp_path / 'checkout' / 'agent' / 'tests' / 'test_capabilities.py'))
    monkeypatch.delenv('LOCAPLAY_F3B_BACKEND', raising=False)
    if explicit_backend:
        monkeypatch.setenv('LOCAPLAY_F3B_BACKEND', str(tmp_path / 'missing-backend'))
        expected = pytest.fail.Exception
        reason = 'Contrato F3B não encontrado'
    else:
        expected = pytest.skip.Exception
        reason = ('contrato F3B ausente: roda quando #61 estiver no checkout '
                  'ou com LOCAPLAY_F3B_BACKEND')
    with pytest.raises(expected, match=reason):
        f3b_adapter.__wrapped__(monkeypatch)


@pytest.fixture
def f3b_adapter(monkeypatch):
    """Carrega os arquivos reais em namespace isolado, sem executar a API.

    F3B é somente leitura. LOCAPLAY_F3B_BACKEND permite outro checkout do #61.
    Sem o checkout padrão, pula o contrato; caminho explícito inválido é erro.
    O contrato nunca é substituído por mock.
    """
    default = Path(__file__).resolve().parents[2] / 'backend'
    backend = Path(os.environ.get('LOCAPLAY_F3B_BACKEND', str(default)))
    directory = backend / 'app' / 'gamebridge'
    for name in ('contract', 'agent_client'):
        path = directory / f'{name}.py'
        if not path.is_file():
            if 'LOCAPLAY_F3B_BACKEND' in os.environ:
                pytest.fail(f'Contrato F3B não encontrado: {path} '
                            '(verifique LOCAPLAY_F3B_BACKEND)')
            pytest.skip('contrato F3B ausente: roda quando #61 estiver no checkout '
                        'ou com LOCAPLAY_F3B_BACKEND')
    monkeypatch.setattr(sys, 'dont_write_bytecode', True)
    package_name = '_f3b_capability_contract'
    package = ModuleType(package_name)
    package.__path__ = [str(backend / 'app')]
    monkeypatch.setitem(sys.modules, package_name, package)
    # Preserva a hierarquia real: o adaptador importa também services/core.
    # MonkeyPatch restaura inclusive os submódulos criados por import_module.
    previous = set(sys.modules)
    try:
        adapter = importlib.import_module(f'{package_name}.gamebridge.agent_client')
        contract = importlib.import_module(f'{package_name}.gamebridge.contract')
    finally:
        for name in set(sys.modules) - previous:
            if name.startswith(package_name + '.'):
                module = sys.modules.pop(name)
                monkeypatch.setitem(sys.modules, name, module)
    return adapter, contract


@pytest.mark.parametrize('agent_guard,api_guard,accepted', [
    (False, False, True),
    (True, True, True),
    (False, True, False),
])
def test_f3b_adapter_checks_real_agent_announcement(
        monkeypatch, f3b_adapter, agent_guard, api_guard, accepted):
    adapter_module, contract = f3b_adapter
    monkeypatch.setenv('AGENT_ENDPOINT_ALLOWLIST',
                       '{"http://127.0.0.1:8765":["127.0.0.1/32"]}')
    ref = contract.ConsoleRef(
        console_id='qa', platform_code='PS4', method='remote_play_direct',
        agent_endpoint='http://127.0.0.1:8765', agent_token='test-command',
        settings={'protected_identity': True, 'expected_account_id': '42',
                  'screen_guard_enabled': api_guard},
    )
    posts = []
    with agent_client(agent_guard) as client:
        # Substitui somente o transporte HTTP; GET e POST executam as rotas reais.
        monkeypatch.setattr(adapter_module.endpoint_http, 'get', client.get)

        def post(url, **kwargs):
            posts.append(url)
            return client.post(url, **kwargs)

        monkeypatch.setattr(adapter_module.endpoint_http, 'post', post)
        adapter = adapter_module.DirectRemotePlayAdapter()
        if accepted:
            result = adapter.health_check(ref)
            assert result.ok
            assert len(posts) == 1
        else:
            with pytest.raises(contract.AdapterError) as exc:
                adapter.health_check(ref)
            assert exc.value.code == 'not_implemented'
            assert posts == []
