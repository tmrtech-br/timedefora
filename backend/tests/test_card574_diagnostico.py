"""Card 574: download do diagnóstico só para superadmin, redigido, limitado ao período e auditado."""
import logging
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
    # O arquivo da API já vem sem dados (SafeFormatter).
    path.write_text(f'{stamp(48)} ERROR locaplay: registro antigo\n'
                    f'{stamp(1)} ERROR locaplay: falha conhecida\n'
                    'Traceback (most recent call last):\n', encoding='utf-8')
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


@pytest.mark.parametrize('role', ['operator', 'admin'])
def test_equipe_abaixo_de_superadmin_recebe_403_de_papel(world, api_log, role):
    # Com MFA confirmado: sem isso o 403 seria o de MFA e o teste passaria mesmo com a rota aberta.
    api, _ = admin_api('curioso', role=role)
    res = api.post(URL)
    assert res.status_code == 403 and res.json()['code'] == 'forbidden', res.text


@pytest.mark.parametrize('roles', [('client',), ('client', 'owner')])
def test_cliente_e_proprietario_recebem_403(world, api_log, roles):
    res = login(make_user('curioso', roles=roles)).post(URL)
    assert res.status_code == 403 and res.json()['code'] == 'forbidden', res.text


def test_superadmin_baixa_redigido_no_periodo_e_fica_auditado(world, api_log, monkeypatch):
    seen = real_agent(monkeypatch, files={
        'agent.log': f'{stamp(0)} INFO event=agent.started\n',
        'agent-tecnico.log': f'{stamp(0)} ERROR consoleagent: token-falso-do-agente maria@exemplo.com npsso={"Ab3" * 21}Z\n',
        'outro.log': f'{stamp(0)} INFO nao deve sair\n'})
    api, user = admin_api()

    res = api.post(f'{URL}?hours=24')

    assert res.status_code == 200, res.text
    assert res.headers['cache-control'] == 'no-store'
    body = res.json()
    content = body['content']
    assert body['filename'].startswith('timedefora-diagnostico-') and body['filename'].endswith('.txt')
    assert 'falha conhecida' in content and 'event=agent.started' in content and '[texto omitido]' in content
    for leak in ('maria@exemplo.com', 'token-falso-do-agente', 'Ab3Ab3', 'registro antigo',
                 'nao deve sair', 'PC da sala'):
        assert leak not in content, leak
    assert seen['url'] == 'http://127.0.0.1:8765/v1/diagnostics/logs'
    assert seen['headers'] == {'Authorization': 'Bearer token-falso-do-agente'}
    with tx() as conn:
        rows = all_(conn, "select actor_user_id, details from audit_logs where action='admin.diagnostics_downloaded'")
    assert len(rows) == 1 and str(rows[0]['actor_user_id']) == str(user['id'])
    assert rows[0]['details']['hours'] == 24 and rows[0]['details']['sources'] == ['api', 'agente 1']


@pytest.mark.parametrize('kwargs,note', [({'status': 404}, 'atualize o ConsoleAgent'),
                                         ({'error': TimeoutError('x')}, 'Agente sem resposta (TimeoutError)')])
def test_agente_indisponivel_nao_impede_o_pacote(world, api_log, monkeypatch, kwargs, note):
    real_agent(monkeypatch, **kwargs)
    res = admin_api()[0].post(URL)
    assert res.status_code == 200, res.text
    assert note in res.json()['content'] and 'falha conhecida' in res.json()['content']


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


def test_limite_de_pedidos_e_aviso_de_agentes_a_mais(world, monkeypatch):
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    with tx() as conn:
        for n in range(diagnostics.MAX_AGENTS + 1):
            insert(conn, 'console_agents', {'name': f'pc{n}', 'host_name': 'x', 'endpoint_url': 'http://127.0.0.1:8765',
                                            'outbound_token_enc': security.encrypt('t'), 'is_simulated': False})
    api = admin_api()[0]
    first = api.post(URL)
    assert 'só os 3 primeiros' in first.json()['content']
    codes = [api.post(URL).status_code for _ in range(6)]
    assert codes[:5] == [200] * 5 and codes[5] == 429


def test_arquivo_da_api_sem_dados_e_stderr_continua(tmp_path, monkeypatch, capsys):
    path = tmp_path / 'api-app.log'
    monkeypatch.setenv('API_LOG_FILE', str(path))
    root = logging.getLogger()
    saved, root.handlers = root.handlers, []
    try:
        diagnostics.configure_api_log()
        logging.getLogger('app.services.payments').warning('falha cliente=%s', 'maria@exemplo.com')
        logging.getLogger('locaplay').error('erro de teste: %s', 'segredofalso')
        logging.getLogger('locaplay').info('informativo nao vai ao stderr')
    finally:
        monkeypatch.delenv('API_LOG_FILE')
        diagnostics.configure_api_log()
        root.handlers = saved
    written = path.read_text(encoding='utf-8')
    assert 'app.services.payments: falha cliente=[..]' in written and 'erro de teste' in written
    assert 'maria@' not in written and 'segredofalso' not in written
    err = capsys.readouterr().err
    assert 'falha cliente=maria@exemplo.com' in err and 'erro de teste: segredofalso' in err
    assert 'informativo' not in err
