"""Card 574: o agente entrega só a cauda de agent.log e agent-tecnico.log."""
from consoleagent.telemetry import recent_logs


def test_so_os_dois_logs_e_com_limite(tmp_path):
    (tmp_path / 'agent.log').write_text('curto\n', encoding='utf-8')
    (tmp_path / 'agent-tecnico.log').write_text('corte-me\n' + 'linha\n' * 100, encoding='utf-8')
    (tmp_path / 'chiaki-1.log').write_text('cru\n', encoding='utf-8')

    files = recent_logs(tmp_path, max_bytes=60)

    assert set(files) == {'agent.log', 'agent-tecnico.log'}
    assert files['agent.log'].strip() == 'curto'
    assert len(files['agent-tecnico.log']) <= 60 and files['agent-tecnico.log'].startswith('linha')


def test_sem_arquivos_devolve_vazio(tmp_path):
    assert recent_logs(tmp_path) == {}


def test_endpoint_exige_o_token_da_api(monkeypatch):
    from fastapi.testclient import TestClient

    from consoleagent import server
    from consoleagent.config import AgentConfig

    monkeypatch.setattr(server, 'recent_logs', lambda: {'agent.log': 'linha'})
    cfg = AgentConfig('http://127.0.0.1:8000', 'token-heartbeat', 'token-comando', consoles={})
    client = TestClient(server.create_app(cfg))

    for headers in ({}, {'Authorization': 'Bearer token-heartbeat'}):
        res = client.get('/v1/diagnostics/logs', headers=headers)
        assert res.status_code == 401 and 'linha' not in res.text
    res = client.get('/v1/diagnostics/logs', headers={'Authorization': 'Bearer token-comando'})
    assert res.json() == {'ok': True, 'files': {'agent.log': 'linha'}}
