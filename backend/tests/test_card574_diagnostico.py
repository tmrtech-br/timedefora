"""Card 574: download do diagnóstico só para superadmin, redigido, limitado ao período e auditado."""
from datetime import datetime, timedelta

import pytest

from app.core import endpoint_http, security
from app.core.db import all_, insert, tx
from app.services import diagnostics

from conftest import admin_api, login, make_user

URL = '/admin/diagnostics/download'


def stamp(hours_ago):
    return (datetime.now() - timedelta(hours=hours_ago)).strftime('%Y-%m-%d %H:%M:%S')


@pytest.fixture
def api_log(tmp_path, monkeypatch):
    path = tmp_path / 'api-app.log'
    path.write_text(f'{stamp(48)} ERROR locaplay: registro antigo\n'
                    f'{stamp(1)} ERROR locaplay: falhou senha=SegredoFalso123 cliente maria@exemplo.com\n'
                    'Traceback linha sem data\n', encoding='utf-8')
    monkeypatch.setenv('API_LOG_FILE', str(path))
    return path


def real_agent(monkeypatch, files=None, status=200, error=None):
    with tx() as conn:
        insert(conn, 'console_agents', {'name': 'PC da sala', 'host_name': 'pc-sala', 'endpoint_url': 'http://127.0.0.1:8765',
                                        'outbound_token_enc': security.encrypt('token-falso-do-agente'), 'is_simulated': False})
    seen = {}

    class Response:
        status_code = status

        def json(self):
            return {'ok': True, 'files': files or {}}

    def fake_get(url, **kwargs):
        seen.update(url=url, **kwargs)
        if error:
            raise error
        return Response()

    monkeypatch.setattr(endpoint_http, 'get', fake_get)
    return seen


@pytest.mark.parametrize('role', ['client', 'operator', 'admin', 'owner'])
def test_quem_nao_e_superadmin_recebe_403(world, api_log, role):
    api = login(make_user('curioso', roles=('client', role) if role != 'client' else ('client',)))
    res = api.post(URL)
    assert res.status_code == 403, res.text
    assert 'SegredoFalso' not in res.text and 'registro' not in res.text


def test_superadmin_baixa_redigido_no_periodo_e_fica_auditado(world, api_log, monkeypatch):
    seen = real_agent(monkeypatch, files={
        'agent.log': f'{stamp(0)} INFO event=agent.started\n',
        'agent-tecnico.log': f'{stamp(0)} ERROR x: token-falso-do-agente npsso={"Ab3" * 21}Z\n',
        'outro.log': f'{stamp(0)} INFO nao deve sair\n'})
    api, user = admin_api()

    res = api.post(f'{URL}?hours=24')

    assert res.status_code == 200, res.text
    assert res.headers['cache-control'] == 'no-store'
    body = res.json()
    content = body['content']
    assert body['filename'].startswith('timedefora-diagnostico-') and body['filename'].endswith('.txt')
    assert 'Traceback linha sem data' in content and 'event=agent.started' in content
    for leak in ('SegredoFalso123', 'maria@exemplo.com', 'token-falso-do-agente', 'Ab3Ab3', 'registro antigo',
                 'nao deve sair', 'PC da sala'):
        assert leak not in content, leak
    assert seen['url'] == 'http://127.0.0.1:8765/v1/diagnostics/logs'
    assert seen['headers'] == {'Authorization': 'Bearer token-falso-do-agente'}
    with tx() as conn:
        rows = all_(conn, "select actor_user_id, details from audit_logs where action='diagnostics.downloaded'")
    assert len(rows) == 1 and str(rows[0]['actor_user_id']) == str(user['id'])
    assert rows[0]['details']['hours'] == 24 and rows[0]['details']['sources'] == ['api', 'agente 1']


@pytest.mark.parametrize('kwargs,note', [({'status': 404}, 'atualize o ConsoleAgent'),
                                         ({'error': TimeoutError('x')}, 'Agente sem resposta (TimeoutError)')])
def test_agente_indisponivel_nao_impede_o_pacote(world, api_log, monkeypatch, kwargs, note):
    real_agent(monkeypatch, **kwargs)
    res = admin_api()[0].post(URL)
    assert res.status_code == 200, res.text
    assert note in res.json()['content'] and 'falhou' in res.json()['content']


def test_sem_arquivo_de_log_avisa_e_nao_quebra(world, monkeypatch):
    monkeypatch.delenv('API_LOG_FILE', raising=False)
    res = admin_api()[0].post(URL)
    assert res.status_code == 200 and 'não está ligado' in res.json()['content']


@pytest.mark.parametrize('hours', [0, 73, -1])
def test_periodo_fora_do_limite_e_recusado(world, hours):
    assert admin_api()[0].post(f'{URL}?hours={hours}').status_code == 422


def test_tamanho_e_limitado_e_a_linha_cortada_e_descartada(tmp_path, monkeypatch):
    path = tmp_path / 'grande.log'
    line = f'{stamp(0)} INFO ' + 'x ' * 400
    path.write_text('\n'.join([line] * 1000), encoding='utf-8')
    text = diagnostics._tail(str(path))
    assert len(text.encode()) <= diagnostics.MAX_BYTES and text.startswith(stamp(0)[:10])
