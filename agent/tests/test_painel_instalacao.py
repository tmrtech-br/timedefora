"""MEL-0097: verificação e instalação de um PC para o agente. Nada instala de verdade: o Sistema é de mentira."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from painel import instalacao as ins
from painel import server, services

OK_TOKEN_A = 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA1'
OK_TOKEN_B = 'BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB2'


class Fake(ins.Sistema):
    """PC configurável: `files` = caminhos existentes, `cmds` = respostas por prefixo de comando."""
    def __init__(self, *, build=22631, free=50.0, files=(), cmds=None, http_map=None, texts=None):
        self.build, self.free = build, free
        self.files = {str(f) for f in files}
        self.cmds = cmds or {}
        self.http_map = http_map or {}
        self.texts = dict(texts or {})
        self.calls, self.http_calls, self.streams, self.written = [], [], [], {}

    def run(self, args, timeout=60, cwd=None, env=None):
        self.calls.append(list(args))
        key = ' '.join(str(a) for a in args)
        for prefix, answer in self.cmds.items():
            if key.startswith(prefix):
                return answer
        return 127, 'não encontrado'

    def ps(self, script, timeout=60, env=None):
        self.calls.append(['ps', script])
        for needle, answer in self.cmds.items():
            if needle.startswith('ps:') and needle[3:] in script:
                return answer
        return 0, 'nao'

    def stream(self, args, on_line, timeout=1800, cwd=None, env=None):
        self.streams.append(list(args))
        on_line('linha de teste')
        for prefix, answer in self.cmds.items():
            if ' '.join(str(a) for a in args).startswith(prefix):
                return answer[0]
        return 0

    def exists(self, path):
        return str(path) in self.files

    def read_text(self, path):
        if str(path) not in self.texts:
            raise FileNotFoundError(path)
        return self.texts[str(path)]

    def write_text(self, path, text):
        self.written[str(path)] = text
        self.texts[str(path)] = text
        self.files.add(str(path))

    def copy(self, src, dst):
        self.written[str(dst)] = self.texts.get(str(src), '')
        self.files.add(str(dst))

    def disk_free_gb(self, path):
        return self.free

    def windows_build(self):
        return self.build

    def hostname(self):
        return 'PC-NOVO'

    def http(self, url, *, method='GET', headers=None, body=None, timeout=6):
        self.http_calls.append((url, method, headers, body))
        return self.http_map.get(url, (0, 'URLError'))


def ctx_for(tmp_path, fake):
    repo, home = tmp_path / 'locaplay', tmp_path / 'Timedefora'
    return ins.Ctx(repo=repo, home=home, s=fake)


def by_id(results):
    return {r['id']: r for r in results}


# --- verificação ----------------------------------------------------------------------------------------------
def test_pc_zerado_lista_o_que_falta_e_planeja_na_ordem(tmp_path):
    fake = Fake()
    res = ins.verificar(ctx_for(tmp_path, fake))
    r = by_id(res)
    assert r['windows']['estado'] == 'ok' and r['disco']['estado'] == 'ok'
    for faltando in ('git', 'python', 'venv', 'pacotes', 'config', 'tarefa'):
        assert r[faltando]['estado'] == 'falta', faltando
    ids = [p['id'] for p in ins.plano(res)]
    assert ids == ['instalar_git', 'instalar_python', 'criar_venv', 'instalar_pacotes', 'criar_config', 'criar_tarefa', 'regra_firewall']
    assert 'iniciar_agente' not in ids  # sem tokens não há o que iniciar
    assert [p for p in ins.plano(res) if p['admin']] == [p for p in ins.plano(res) if p['id'] == 'regra_firewall']


def test_windows_10_e_disco_cheio_sao_reprovados(tmp_path):
    r = by_id(ins.verificar(ctx_for(tmp_path, Fake(build=19045, free=1.0))))
    assert r['windows']['estado'] == 'falta' and 'Windows 11' in r['windows']['detalhe']
    assert r['disco']['estado'] == 'falta'


def test_chiaki_e_vigem_so_aparecem_quando_marcados(tmp_path):
    ctx = ctx_for(tmp_path, Fake())
    off = by_id(ins.verificar(ctx))['chiaki']
    assert off['estado'] == 'info' and off['correcao'] is None
    ctx.usa_chiaki = True
    on = by_id(ins.verificar(ctx))['chiaki']
    assert on['estado'] == 'falta' and 'chiaki-ng' in on['detalhe'] and on['correcao'] is None
    assert not any(p['id'].startswith('instalar_chiaki') for p in ins.plano(ins.verificar(ctx)))


def test_pc_completo_nao_planeja_nada(tmp_path):
    repo, home = tmp_path / 'locaplay', tmp_path / 'Timedefora'
    venv = home / 'agent-venv' / 'Scripts' / 'python.exe'
    cfg = repo / 'agent' / 'config.json'
    req = repo / 'agent' / 'requirements.txt'
    fake = Fake(files=[repo / '.git', venv, cfg, req], texts={str(req): 'fastapi>=0.115\n', str(cfg): json.dumps(
        {'api_url': 'https://api.exemplo.com', 'agent_token': OK_TOKEN_A, 'api_to_agent_token': OK_TOKEN_B, 'consoles': {'PS5-1': {}}})},
        cmds={'git --version': (0, 'git version 2.50'), 'py -3.11': (0, 'C:\\Py311\\python.exe\n3.11'),
              'winget --version': (0, 'v1.9'), str(venv) + ' --version': (0, 'Python 3.11.9'),
              str(venv) + ' -m pip': (0, 'Requirement already satisfied'),
              str(venv) + ' -c import av': (0, 'ok'), str(venv) + ' -c from winrt': (0, 'ok'),
              'git -C ' + str(repo) + ' remote': (0, 'https://github.com/tmrtech-br/timedefora.git'),
              'git -C ' + str(repo) + ' status': (0, ''), 'git -C ' + str(repo) + ' fetch': (0, ''),
              'git -C ' + str(repo) + ' rev-list': (0, '0\t0'),
              'ps:TASK': (0, 'sim')},
        http_map={'https://api.exemplo.com/health': (200, 'ok'), 'http://127.0.0.1:8765/': (200, 'ok')})
    fake.ps = lambda script, timeout=60, env=None: (0, 'sim')
    res = ins.verificar(ctx_for(tmp_path, fake))
    estados = {r['id']: r['estado'] for r in res}
    assert estados['config'] == 'ok' and estados['pacotes'] == 'ok' and estados['repo'] == 'ok' and estados['agente'] == 'ok'
    assert ins.plano(res) == []


def test_pacotes_faltando_listam_so_nomes(tmp_path):
    repo, home = tmp_path / 'locaplay', tmp_path / 'Timedefora'
    venv = home / 'agent-venv' / 'Scripts' / 'python.exe'
    req = repo / 'agent' / 'requirements.txt'
    fake = Fake(files=[venv, req], texts={str(req): 'aiortc==1.17.0\n'}, cmds={str(venv) + ' --version': (0, 'Python 3.11.9'),
                                    str(venv) + ' -m pip': (0, 'Would install aiortc-1.17.0 psutil-5.9.8')})
    r = by_id(ins.verificar(ctx_for(tmp_path, fake)))
    assert r['pacotes']['estado'] == 'falta' and 'aiortc' in r['pacotes']['detalhe'] and '1.17.0' not in r['pacotes']['detalhe']
    assert r['pacotes']['correcao'] == 'instalar_pacotes'


def test_config_com_api_local_pede_https_em_pc_de_agente(tmp_path):
    repo = tmp_path / 'locaplay'
    cfg = repo / 'agent' / 'config.json'
    fake = Fake(files=[cfg], texts={str(cfg): json.dumps({'api_url': 'http://127.0.0.1:8000', 'agent_token': OK_TOKEN_A, 'api_to_agent_token': OK_TOKEN_B})})
    assert by_id(ins.verificar(ctx_for(tmp_path, fake)))['config']['estado'] == 'atencao'


def test_checagem_quebrada_nao_derruba_a_tela(tmp_path, monkeypatch):
    monkeypatch.setattr(ins, 'CHECKS', (lambda ctx, memo: 1 / 0, ins.c_windows))
    res = ins.verificar(ctx_for(tmp_path, Fake()))
    assert len(res) == 2 and res[0]['estado'] == 'atencao'


# --- plano e passos ---------------------------------------------------------------------------------------------
def test_validar_ids_aceita_so_passos_conhecidos_sem_repetir_e_ordena():
    assert ins.validar_ids(['criar_venv', 'instalar_git']) == ['instalar_git', 'criar_venv']
    for bad in (None, [], ['rm -rf'], ['criar_venv', 'criar_venv'], 'criar_venv', [1], ['criar_venv', 'x']):
        assert ins.validar_ids(bad) is None


def test_plano_mostra_comando_sem_segredo():
    res = [{'id': 'git', 'estado': 'falta', 'correcao': 'instalar_git'}, {'id': 'config', 'estado': 'ok', 'correcao': None},
           {'id': 'agente', 'estado': 'info', 'correcao': None}]
    plan = ins.plano(res)
    assert [p['id'] for p in plan] == ['instalar_git', 'iniciar_agente']
    assert all('token' not in p['comando'].lower() for p in plan)


def run_job(ctx, ids):
    job = ins.Job()
    assert job.start(ctx, ids)[0]
    for _ in range(100):
        if not job.snapshot()['rodando']:
            break
        time.sleep(0.02)
    return job.snapshot()


def test_job_executa_em_ordem_e_para_na_primeira_falha(tmp_path):
    fake = Fake(cmds={'winget install --id Git.Git': (1,)})
    snap = run_job(ctx_for(tmp_path, fake), ['instalar_git', 'instalar_python'])
    assert [p['estado'] for p in snap['passos']] == ['falhou', 'pulado'] and snap['ok'] is False
    assert any('winget' in ' '.join(c) for c in fake.streams) and len(fake.streams) == 1


def test_job_aceita_winget_ja_instalado(tmp_path):
    fake = Fake(cmds={'winget install --id Git.Git': (0x8A15002B,)})
    snap = run_job(ctx_for(tmp_path, fake), ['instalar_git'])
    assert snap['passos'][0]['estado'] == 'ok' and snap['ok'] is True


def test_firewall_recusado_nao_barra_o_resto(tmp_path):
    fake = Fake()  # 'ps' sempre responde "nao": a regra não aparece
    ctx = ctx_for(tmp_path, fake)
    snap = run_job(ctx, ['regra_firewall', 'criar_config'])
    assert [p['estado'] for p in snap['passos']] == ['atencao', 'ok'] and snap['ok'] is True


def test_segunda_instalacao_simultanea_e_recusada(tmp_path):
    started, release = threading.Event(), threading.Event()

    class Slow(Fake):
        def stream(self, args, on_line, **k):
            started.set()
            release.wait(5)
            return 0
    job = ins.Job()
    ctx = ctx_for(tmp_path, Slow())
    assert job.start(ctx, ['instalar_git'])[0]
    started.wait(2)
    assert job.start(ctx, ['instalar_git'])[0] is False
    release.set()


def test_registro_do_job_esconde_segredos(tmp_path):
    job = ins.Job()
    job._log('Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345')
    assert 'abcdefghijklmnopqrstuvwxyz012345' not in ' '.join(job.snapshot()['linhas'])


def test_criar_config_nao_sobrescreve(tmp_path):
    cfg = tmp_path / 'locaplay' / 'agent' / 'config.json'
    fake = Fake(files=[cfg])
    ins.s_criar_config(ctx_for(tmp_path, fake), lambda t: None)
    assert fake.written == {}


# --- tokens --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize('url', ['', 'http://api.exemplo.com', 'ftp://x', 'javascript:alert(1)', 'https://'])
def test_tokens_url_invalida(tmp_path, url):
    fake = Fake()
    out = ins.salvar_tokens(ctx_for(tmp_path, fake), url, OK_TOKEN_A, OK_TOKEN_B)
    assert out['ok'] is False and not fake.http_calls and not fake.written


@pytest.mark.parametrize('a,b', [('curto', OK_TOKEN_B), (OK_TOKEN_A, 'com espaço no meio 1234567890'), (OK_TOKEN_A, OK_TOKEN_A), ('', '')])
def test_tokens_formato_invalido(tmp_path, a, b):
    fake = Fake()
    assert ins.salvar_tokens(ctx_for(tmp_path, fake), 'https://api.exemplo.com', a, b)['ok'] is False
    assert not fake.http_calls and not fake.written


@pytest.mark.parametrize('status', [401, 500, 0])
def test_tokens_recusados_pela_api_nao_gravam(tmp_path, status):
    fake = Fake(http_map={'https://api.exemplo.com/agents/heartbeat': (status, '')})
    out = ins.salvar_tokens(ctx_for(tmp_path, fake), 'https://api.exemplo.com', OK_TOKEN_A, OK_TOKEN_B)
    assert out['ok'] is False and not fake.written
    assert OK_TOKEN_A not in json.dumps(out)


def test_tokens_validos_gravam_config_preservando_o_resto(tmp_path):
    repo = tmp_path / 'locaplay'
    cfg = repo / 'agent' / 'config.json'
    fake = Fake(files=[cfg], texts={str(cfg): json.dumps({'api_url': 'x', 'agent_token': 'COLE_AQUI', 'api_to_agent_token': 'COLE_AQUI',
                                                         'listen_port': 8765, 'consoles': {'PS5-1': {'host': '10.0.0.9'}}})},
                http_map={'https://api.exemplo.com/agents/heartbeat': (200, '{}')})
    out = ins.salvar_tokens(ctx_for(tmp_path, fake), 'https://api.exemplo.com/', OK_TOKEN_A, OK_TOKEN_B)
    assert out['ok'] is True
    saved = json.loads(fake.written[str(cfg)])
    assert saved['api_url'] == 'https://api.exemplo.com' and saved['agent_token'] == OK_TOKEN_A and saved['api_to_agent_token'] == OK_TOKEN_B
    assert saved['listen_port'] == 8765 and saved['consoles'] == {'PS5-1': {'host': '10.0.0.9'}}
    assert any('config.json.bak-' in p for p in fake.written)  # cópia de segurança antes de gravar
    assert OK_TOKEN_A not in json.dumps(out) and OK_TOKEN_B not in json.dumps(out)
    url, method, headers, body = fake.http_calls[0]
    assert method == 'POST' and headers['Authorization'] == f'Bearer {OK_TOKEN_A}'
    assert 'agent_version' not in body  # a validação não pode trocar a versão registrada do agente


def test_tokens_sem_config_usam_o_exemplo(tmp_path):
    example = tmp_path / 'locaplay' / 'agent' / 'config.example.json'
    fake = Fake(files=[example], texts={str(example): json.dumps({'api_url': 'x', 'agent_token': 'COLE_', 'api_to_agent_token': 'COLE_', 'consoles': {}})},
                http_map={'https://api.exemplo.com/agents/heartbeat': (200, '{}')})
    assert ins.salvar_tokens(ctx_for(tmp_path, fake), 'https://api.exemplo.com', OK_TOKEN_A, OK_TOKEN_B)['ok'] is True


# --- agentes por PC -------------------------------------------------------------------------------------------------
def fleet_ctx(tmp_path, status, payload):
    cfg = tmp_path / 'locaplay' / 'agent' / 'config.json'
    fake = Fake(files=[cfg], texts={str(cfg): json.dumps({'api_url': 'https://api.exemplo.com', 'agent_token': OK_TOKEN_A, 'api_to_agent_token': OK_TOKEN_B})},
                http_map={'https://api.exemplo.com/agents/fleet': (status, json.dumps(payload))})
    return ctx_for(tmp_path, fake), fake


def test_agentes_lista_pc_de_cada_um_e_marca_este(tmp_path):
    ctx, fake = fleet_ctx(tmp_path, 200, {'agents': [
        {'name': 'Agente A', 'host_name': 'TMA', 'agent_version': '0.2.0', 'status': 'online', 'consoles': 2, 'max_simultaneous_consoles': 4, 'self': False},
        {'name': 'Agente B', 'host_name': 'OUTRO', 'agent_version': '0.2.0', 'status': 'online', 'consoles': 0, 'max_simultaneous_consoles': 2, 'self': True}]})
    out = ins.agentes(ctx)
    assert out['ok'] and [a['pc'] for a in out['agentes']] == ['TMA', 'OUTRO']
    assert out['agentes'][1]['este_pc'] is True and out['agentes'][1]['nome_pc_diferente'] is True  # cadastro diz OUTRO, o PC é PC-NOVO
    assert out['agentes'][0]['nome_pc_diferente'] is False
    assert fake.http_calls[0][2]['Authorization'] == f'Bearer {OK_TOKEN_A}'


def test_agentes_api_antiga_e_sem_token(tmp_path):
    ctx, _ = fleet_ctx(tmp_path, 404, {})
    assert ins.agentes(ctx)['ok'] is False and 'atualize a API' in ins.agentes(ctx)['mensagem']
    sem = ctx_for(tmp_path / 'x', Fake())
    assert ins.agentes(sem)['ok'] is False


# --- servidor -------------------------------------------------------------------------------------------------------
@pytest.fixture()
def painel(monkeypatch, tmp_path):
    monkeypatch.setattr(services, 'HOME', tmp_path)
    srv = server.PainelServer(0, token='tok-de-teste')
    threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def call(srv, path, body=None, cookie=True, origin=None):
    import urllib.error
    import urllib.request
    headers = {'Cookie': 'painel=tok-de-teste'} if cookie else {}
    if origin:
        headers['Origin'] = origin
    req = urllib.request.Request(f'http://127.0.0.1:{srv.port}{path}', data=json.dumps(body).encode() if body is not None else None, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        return e.code, {}


def test_endpoints_exigem_cookie_e_origem(painel):
    for path, body in (('/api/instalacao', None), ('/api/instalacao/job', None), ('/api/agentes', None),
                       ('/api/instalacao/executar', {'passos': ['criar_config']}), ('/api/instalacao/tokens', {})):
        assert call(painel, path, body, cookie=False)[0] == 403, path
    assert call(painel, '/api/instalacao/executar', {'passos': ['criar_config']}, origin='http://evil.example')[0] == 403


def test_executar_recusa_plano_invalido_e_pc_com_agente(painel, monkeypatch):
    assert call(painel, '/api/instalacao/executar', {'passos': ['formatar_disco']})[0] == 400
    monkeypatch.setattr(services, 'find_processes', lambda name: [object()])
    status, _ = call(painel, '/api/instalacao/executar', {'passos': ['criar_config']})
    assert status == 409


# --- PC só de agente e tela -------------------------------------------------------------------------------------------
def test_pc_so_de_agente_nao_cobra_api_nem_tunel(tmp_path, monkeypatch):
    monkeypatch.setattr(services, 'HOME', tmp_path)
    monkeypatch.setattr(services, 'find_processes', lambda name: [])
    assert services.used_services() == ('agente',)
    (tmp_path / 'db-password.dpapi').write_text('x')
    assert services.used_services() == ('agente', 'api')
    (tmp_path / 'tunnel-token.dpapi').write_text('x')
    assert services.used_services() == ('agente', 'api', 'tunel')


def test_servico_em_execucao_conta_mesmo_sem_segredo(tmp_path, monkeypatch):
    monkeypatch.setattr(services, 'HOME', tmp_path)
    monkeypatch.setattr(services, 'find_processes', lambda name: [object()] if name == 'api' else [])
    assert services.used_services() == ('agente', 'api')


def test_resumo_de_pc_de_agente_nao_acusa_api_parada(tmp_path, monkeypatch):
    monkeypatch.setattr(services, 'HOME', tmp_path)
    monkeypatch.setattr(services, 'find_processes', lambda name: [])
    seen = []
    monkeypatch.setattr(services, 'service_state', lambda s: seen.append(s) or {'id': s, 'estado': 'rodando', 'nome': s})
    monkeypatch.setattr(services, 'session_state', lambda: {})
    monkeypatch.setattr(services, 'system_state', lambda: {})
    snap = services.snapshot()
    assert seen == ['agente'] and snap['resumo']['nivel'] == 'ok'


def test_html_nao_repete_declaracoes_de_nivel_superior():
    """Um `const` repetido derruba o script inteiro do painel (aconteceu com ROTULO)."""
    import re
    html = (Path(server.__file__).parent / 'static' / 'index.html').read_text(encoding='utf-8')
    script = html[html.index('<script>'):html.index('</script>')]
    names = []
    for line in script.splitlines():
        m = re.match(r'(?:const|let|var|function|async function)\s+([A-Za-z_$][\w$]*)', line)
        if m:
            names += [m.group(1)]
        if line.startswith(('let ', 'const ')):  # declarações em lista: let a = 1, b = 2;
            names += re.findall(r',\s*([A-Za-z_$][\w$]*)\s*=', line)
    repetidos = {n for n in names if names.count(n) > 1}
    assert not repetidos, repetidos


# --- vgamepad só com a rota chiaki-ng --------------------------------------------------------------------------------
def test_requirements_sem_vgamepad_a_menos_que_chiaki(tmp_path):
    req = tmp_path / 'locaplay' / 'agent' / 'requirements.txt'
    fake = Fake(files=[req], texts={str(req): 'fastapi>=0.115\nvgamepad>=0.1.0     # controle\naiortc==1.17.0\n'})
    ctx = ctx_for(tmp_path, fake)
    path = ins.requirements_path(ctx)
    assert path == ctx.home / 'requirements-agente.txt'
    assert 'vgamepad' not in fake.texts[str(path)] and 'aiortc==1.17.0' in fake.texts[str(path)]
    ctx.usa_chiaki = True
    assert ins.requirements_path(ctx) == req


def test_instalar_pacotes_usa_a_copia_sem_vgamepad(tmp_path):
    req = tmp_path / 'locaplay' / 'agent' / 'requirements.txt'
    venv = tmp_path / 'Timedefora' / 'agent-venv' / 'Scripts' / 'python.exe'
    fake = Fake(files=[req, venv], texts={str(req): 'fastapi>=0.115\nvgamepad>=0.1.0\n'})
    ins.s_instalar_pacotes(ctx_for(tmp_path, fake), lambda t: None)
    assert fake.streams and fake.streams[0][-1].endswith('requirements-agente.txt')
