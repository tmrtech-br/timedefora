"""Testes de autenticação, CSRF e rotas HTTP dos menus Testes e Backup (cards 451 e 452)."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from painel import server
from painel.backup_service import BackupService
from painel.git_flow import CmdResult, GitFlowService
from painel.test_supervisor import GuardResult, TestSupervisor


def _request(srv: server.PainelServer, path: str, headers=None, data: bytes | None = None):
    req = urllib.request.Request(f'http://127.0.0.1:{srv.port}{path}', headers=headers or {}, data=data)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _csrf_headers(srv: server.PainelServer, token: str = 'tok-csrf') -> dict[str, str]:
    return {
        'Cookie': f'painel={token}',
        'Origin': f'http://127.0.0.1:{srv.port}',
        'Content-Type': 'application/json',
        'X-Painel-Request': '1',
    }


@pytest.fixture()
def painel_srv(tmp_path):
    allowed = tmp_path / '_worktrees'
    wt = allowed / 'wt-srv'
    (wt / 'scripts').mkdir(parents=True)
    (wt / '.git').write_text('gitdir: ../.git/worktrees/wt-srv', encoding='utf-8')
    (wt / 'scripts' / 'ci_local.py').write_text('# stub\n', encoding='utf-8')

    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'sup-state',
        session_checker=lambda: GuardResult('active', ['NVENC ativo']),
        git_head_fn=lambda _: 'abc123456789',
    )

    def fake_cmd(args, cwd, timeout=30):
        if args[0] == 'git':
            if 'rev-parse' in args and '--abbrev-ref' in args:
                return CmdResult(0, 'fase4/googleai-451\n', '')
            if 'rev-parse' in args and 'HEAD' in args:
                return CmdResult(0, 'abc123456789\n', '')
            if 'remote' in args:
                return CmdResult(0, 'https://github.com/tmrtech-br/timedefora.git\n', '')
            if 'status' in args:
                return CmdResult(0, '', '')
            if 'diff' in args:
                return CmdResult(0, 'agent/painel/server.py\n', '')
        if args[0] == 'gh' and args[1:3] == ['auth', 'status']:
            return CmdResult(0, 'Logged in to github.com account devuser', '')
        if args[0] == 'gh' and args[1] == 'api':
            return CmdResult(1, '', 'HTTP 403')
        return CmdResult(1, '', 'nao simulado')

    gf = GitFlowService(default_worktree=wt, allowed_worktrees_root=allowed, supervisor=sup, run_cmd=fake_cmd)

    class FakeInstaller:
        def __init__(self, config, hooks=None):
            self.s = config
            self.header = {'mode': config.scope, 'created': '2026-12-20T12:00:00-03:00', 'files': 2, 'partial': False}
            self.packed = False
            self.newer_files = []
            self.newer_secrets = []

        def preflight(self):
            return None

        def save(self):
            self.s.result = self.s.backup / 'TimeDeFora-sistema.tdfbackup'

        def steps(self):
            return [('Conferir', self.preflight)]

    bs = BackupService(
        FakeInstaller,
        lambda **kw: SimpleNamespace(**kw, missing=[], warnings=[], preserved_newer=[], report='', result=None),
        history_dir=tmp_path / 'bak-hist',
        session_checker=lambda: {'status': 'idle', 'reasons': []},
        in_test_mode=True,
    )

    srv = server.PainelServer(0, token='tok-csrf', test_supervisor=sup, git_flow=gf, backup_service=bs)
    t = threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize('path', [
    '/api/testes',
    '/api/git',
    '/api/actions',
    '/api/backup/historico',
    '/api/backup/estado',
])
def test_new_get_endpoints_require_cookie_and_host(painel_srv, path):
    assert _request(painel_srv, path)[0] == 403
    assert _request(painel_srv, path, {'Cookie': 'painel=tok-csrf', 'Host': 'evil.test'})[0] == 403
    status, body = _request(painel_srv, path, {'Cookie': 'painel=tok-csrf'})
    assert status == 200
    assert isinstance(json.loads(body), dict)


@pytest.mark.parametrize('path', [
    '/api/testes/iniciar',
    '/api/testes/pausar',
    '/api/testes/retomar',
    '/api/testes/parar',
    '/api/git/branch',
    '/api/git/push',
    '/api/git/pr',
    '/api/backup/criar',
    '/api/backup/verificar',
    '/api/backup/conferir',
    '/api/backup/restaurar',
])
def test_new_post_endpoints_enforce_strict_csrf_and_cookie(painel_srv, path):
    good = _csrf_headers(painel_srv)
    payload = b'{}'
    # Sem cookie
    assert _request(painel_srv, path, {k: v for k, v in good.items() if k != 'Cookie'}, payload)[0] == 403
    # Sem Origin
    assert _request(painel_srv, path, {k: v for k, v in good.items() if k != 'Origin'}, payload)[0] == 403
    # Origin estrangeiro
    assert _request(painel_srv, path, {**good, 'Origin': 'http://evil.test'}, payload)[0] == 403
    # Sem X-Painel-Request
    assert _request(painel_srv, path, {k: v for k, v in good.items() if k != 'X-Painel-Request'}, payload)[0] == 403
    # Content-Type simples (text/plain)
    assert _request(painel_srv, path, {**good, 'Content-Type': 'text/plain'}, payload)[0] == 403
    # Com todos os cabeçalhos válidos -> 200
    status, body = _request(painel_srv, path, good, payload)
    assert status == 200
    assert isinstance(json.loads(body), dict)


def test_endpoints_functional_flow_and_no_password_echo(painel_srv, tmp_path):
    hdr = _csrf_headers(painel_srv)

    # Testes bloqueados por sessão ativa (sem override via corpo)
    st, body = _request(
        painel_srv, '/api/testes/iniciar', hdr,
        json.dumps({'confirm_unverified_session': True, 'no_pause': True}).encode(),
    )
    data = json.loads(body)
    assert st == 200 and data['ok'] is False and data['bloqueado'] is True

    # Git inspect + Actions indisponível
    _, gbody = _request(painel_srv, '/api/git', {'Cookie': 'painel=tok-csrf'})
    gdata = json.loads(gbody)
    assert gdata['ok'] and gdata['branch_atual'] == 'fase4/googleai-451' and gdata['teste_local_aprovado'] is False

    _, abody = _request(painel_srv, '/api/actions', {'Cookie': 'painel=tok-csrf'})
    adata = json.loads(abody)
    assert adata['ok'] and adata['disponivel'] is False

    # Backup verificar e restaurar exigindo plano_id conferido e confirmação, sem vazar senha
    pwd = 'SenhaSecretoDoRequest123!'
    bak = tmp_path / 'a.tdfbackup'
    bak.write_bytes(b'pack')
    st_v, vbody = _request(
        painel_srv, '/api/backup/verificar', hdr,
        json.dumps({'arquivo': str(bak), 'raiz': str(tmp_path), 'senha': pwd, 'modo': 'sistema'}).encode(),
    )
    vdata = json.loads(vbody)
    assert st_v == 200 and vdata['ok'] is True
    assert pwd not in vbody.decode('utf-8')

    # Restaurar sem plano_id é recusado mesmo com confirmado=True
    st_r0, rbody0 = _request(
        painel_srv, '/api/backup/restaurar', hdr,
        json.dumps({'arquivo': str(bak), 'raiz': str(tmp_path), 'senha': pwd, 'modo': 'sistema', 'confirmado': True}).encode(),
    )
    rdata0 = json.loads(rbody0)
    assert st_r0 == 200 and rdata0['ok'] is False
    assert pwd not in rbody0.decode('utf-8')

    # Conferir gera plano_id; restaurar com plano_id passa uma vez e recusa reutilização
    st_c, cbody = _request(
        painel_srv, '/api/backup/conferir', hdr,
        json.dumps({'arquivo': str(bak), 'raiz': str(tmp_path), 'senha': pwd, 'modo': 'sistema'}).encode(),
    )
    cdata = json.loads(cbody)
    assert st_c == 200 and cdata['ok'] is True and cdata['plano_id']
    st_r1, rbody1 = _request(
        painel_srv, '/api/backup/restaurar', hdr,
        json.dumps({'arquivo': str(bak), 'raiz': str(tmp_path), 'senha': pwd, 'modo': 'sistema',
                    'confirmado': True, 'plano_id': cdata['plano_id']}).encode(),
    )
    assert st_r1 == 200 and json.loads(rbody1)['ok'] is True
    st_r2, rbody2 = _request(
        painel_srv, '/api/backup/restaurar', hdr,
        json.dumps({'arquivo': str(bak), 'raiz': str(tmp_path), 'senha': pwd, 'modo': 'sistema',
                    'confirmado': True, 'plano_id': cdata['plano_id']}).encode(),
    )
    assert st_r2 == 200 and json.loads(rbody2)['ok'] is False
    assert pwd not in rbody1.decode('utf-8')


def test_index_html_matches_approved_prototype_v2_and_security_rules():
    html = (server.STATIC / 'index.html').read_text(encoding='utf-8')
    # Menu lateral com Testes e Backup
    assert 'data-v="testes"' in html and '>Testes<' in html
    assert 'data-v="backup"' in html and '>Backup<' in html
    # Vista Testes: aviso fail-closed, execução local, pausa entre etapas, Actions, Git/PR
    assert 'id="vista-testes"' in html
    assert 'Uma verificação indisponível bloqueia o início.' in html
    assert 'Pausar solicita uma pausa segura entre etapas.' in html
    assert 'Minutos restantes: indisponível' in html
    assert 'Correções comuns seguem em blocos de 3 a 6; urgente pode ir sozinho.' in html
    assert 'Criar branch' in html and 'Enviar ao GitHub' in html and 'Abrir PR' in html
    # Vista Backup: 4 abas, aviso nuvem/Orca, confirmação de restauração vinculada ao plano_id e nota do EXE independente
    assert 'id="vista-backup"' in html
    assert 'O banco de dados na nuvem não está incluído. O modo Full exige que o Orca esteja fechado.' in html
    for tab in ('criar', 'restaurar', 'verificar', 'historico'):
        assert f'data-btab="{tab}"' in html
        assert f'id="btab-{tab}"' in html
    assert 'Conferir restauração' in html
    assert 'invalidarPlanoRestaurar' in html
    assert 'plano_id: planoId' in html
    assert 'Recuperação em outro PC' in html
    assert 'O aplicativo independente Backup e Restauração continua disponível' in html
    # Segurança na interface: cabeçalho CSRF e nenhum atalho de bypass de sessão
    assert "'X-Painel-Request': '1'" in html
    assert 'confirm-unverified-session' not in html
    assert '--no-pause' not in html
    assert 'localStorage' not in html
    assert 'sessionStorage' not in html

