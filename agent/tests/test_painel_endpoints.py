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
            if 'worktree' in args and 'list' in args:
                porcelain = (
                    f'worktree {(tmp_path / "locaplay").as_posix()}\n'
                    'HEAD 0000000000000000000000000000000000000000\n'
                    'branch refs/heads/main\n\n'
                    f'worktree {wt.as_posix()}\n'
                    'HEAD abc1234567890000000000000000000000000000\n'
                    'branch refs/heads/fase4/googleai-451\n'
                )
                return CmdResult(0, porcelain, '')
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
            if 'log' in args:
                return CmdResult(0, 'Card 451: painel de testes\n', '')
            if 'show-ref' in args:
                return CmdResult(1, '', '')
        if args[0] == 'gh' and args[1:3] == ['auth', 'status']:
            return CmdResult(0, 'Logged in to github.com account devuser', '')
        if args[0] == 'gh' and args[1] == 'api':
            return CmdResult(1, '', 'HTTP 403')
        if args[0] == 'gh' and args[1:3] == ['repo', 'view']:
            return CmdResult(1, '', 'unavailable')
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
    '/api/worktrees',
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
    # Card 461: seletor de worktree, hidden eficaz, feedback visível e botões padronizados na vista Testes
    assert '[hidden] { display: none !important; }' in html
    assert '<select id="tst-worktree"' in html
    assert 'id="tst-acao-msg"' in html
    assert 'aplicarSugestaoGit' in html
    vista_testes_start = html.index('id="vista-testes"')
    vista_testes_end = html.index('id="vista-backup"')
    vista_testes_html = html[vista_testes_start:vista_testes_end]
    assert 'btn sm' not in vista_testes_html
    assert 'type="password"' not in vista_testes_html


def test_card461_worktrees_verify_and_start_pause_resume_http_flow(tmp_path):
    import time

    class _FakeProc:
        def __init__(self, *, lines=None, rc=0, gate=None):
            self.pid = -1
            self._rc = rc
            self._gate = gate
            self._done = threading.Event()
            self.terminated = False
            self._output = list(lines or [])
            self.stdout = self._iter_lines()
            if gate is None:
                self._done.set()

        def _iter_lines(self):
            for ln in self._output:
                yield ln
            if self._gate is not None:
                self._gate.wait(timeout=5.0)
            self._done.set()

        def poll(self):
            if self.terminated:
                return self._rc if self._rc != 0 else -15
            if self._gate is not None and not self._gate.is_set():
                return None
            return self._rc if self._done.is_set() else None

        def terminate(self):
            self.terminated = True
            if self._gate is not None:
                self._gate.set()
            self._done.set()

        def kill(self):
            self.terminate()

        def wait(self, timeout=None):
            self._done.wait(timeout=timeout)
            return self.poll()

    allowed = tmp_path / '_worktrees'
    wt = allowed / 'wt-http'
    (wt / 'scripts').mkdir(parents=True)
    (wt / '.git').write_text('gitdir: ../.git/worktrees/wt-http', encoding='utf-8')
    (wt / 'scripts' / 'ci_local.py').write_text('# stub\n', encoding='utf-8')
    prod = tmp_path / 'locaplay'
    (prod / 'scripts').mkdir(parents=True)
    (prod / '.git').mkdir()
    (prod / 'scripts' / 'ci_local.py').write_text('# prod\n', encoding='utf-8')

    gate_stage1 = threading.Event()
    started_stage1 = threading.Event()
    guard_state = {'res': GuardResult('idle')}

    def popen(cmd, cwd, env):
        stage = cmd[cmd.index('--only') + 1]
        if stage == 'unit':
            started_stage1.set()
            return _FakeProc(lines=['unit ok\n'], rc=0, gate=gate_stage1)
        return _FakeProc(lines=[f'{stage} ok\n'], rc=0)

    sup = TestSupervisor(
        default_repo_root=prod,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'state',
        session_checker=lambda: guard_state['res'],
        popen_fn=popen,
        during_poll_seconds=10.0,
        git_head_fn=lambda _: 'deadbeef1234',
    )

    def fake_cmd(args, cwd, timeout=30):
        if args[0] == 'git' and 'worktree' in args and 'list' in args:
            out = (
                f'worktree {prod.as_posix()}\nHEAD 111\nbranch refs/heads/main\n\n'
                f'worktree {wt.as_posix()}\nHEAD deadbeef1234\nbranch refs/heads/orca/wt-http\n'
            )
            return CmdResult(0, out, '')
        return CmdResult(1, '', 'nao simulado')

    gf = GitFlowService(default_worktree=prod, allowed_worktrees_root=allowed, supervisor=sup, run_cmd=fake_cmd)
    srv = server.PainelServer(0, token='tok-461', test_supervisor=sup, git_flow=gf)
    t = threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    t.start()
    try:
        cookie = {'Cookie': 'painel=tok-461'}
        hdr = _csrf_headers(srv, token='tok-461')

        # 1) /api/worktrees lista apenas dev worktrees e exclui producao
        st_wt, body_wt = _request(srv, '/api/worktrees', cookie)
        d_wt = json.loads(body_wt)
        assert st_wt == 200 and d_wt['ok'] is True
        assert [w['nome'] for w in d_wt['worktrees']] == ['wt-http']

        # 2) /api/testes?verificar=1 atualiza guarda mesmo quando worktree informado e producao (bug #2)
        st_v, body_v = _request(srv, f'/api/testes?verificar=1&worktree={prod.as_posix()}', cookie)
        d_v = json.loads(body_v)
        assert st_v == 200
        assert d_v['guarda']['status'] == 'idle' and d_v['guarda']['verificado_em']
        assert d_v['verificacao']['status'] == 'idle' and d_v['verificacao']['pode_executar'] is True
        assert 'produção' in d_v.get('worktree_erro', '').lower()
        assert d_v['worktree'] == ''

        # 3) Retomar sem execucao pausada retorna mensagem explicita
        st_r0, body_r0 = _request(srv, '/api/testes/retomar', hdr, b'{}')
        d_r0 = json.loads(body_r0)
        assert st_r0 == 200 and d_r0['ok'] is False and 'pausada' in d_r0['mensagem'].lower()

        # 4) Iniciar -> Pausar -> Retomar -> Aprovado via HTTP
        st_i, body_i = _request(srv, '/api/testes/iniciar', hdr, json.dumps({'worktree': str(wt)}).encode())
        assert st_i == 200 and json.loads(body_i)['ok'] is True
        assert started_stage1.wait(timeout=3.0)

        st_p, body_p = _request(srv, '/api/testes/pausar', hdr, b'{}')
        assert st_p == 200 and json.loads(body_p)['ok'] is True
        gate_stage1.set()

        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            _, b = _request(srv, '/api/testes', cookie)
            if json.loads(b)['estado'] == 'pausado':
                break
            time.sleep(0.03)
        _, b_paused = _request(srv, '/api/testes', cookie)
        d_paused = json.loads(b_paused)
        assert d_paused['estado'] == 'pausado' and d_paused['pode_retomar'] is True

        st_res, body_res = _request(srv, '/api/testes/retomar', hdr, b'{}')
        assert st_res == 200 and json.loads(body_res)['ok'] is True

        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            _, b = _request(srv, '/api/testes', cookie)
            if json.loads(b)['estado'] == 'aprovado':
                break
            time.sleep(0.03)
        _, b_done = _request(srv, '/api/testes', cookie)
        assert json.loads(b_done)['estado'] == 'aprovado'
    finally:
        srv.shutdown()
        srv.server_close()


def test_card463_464_http_worktrees_identity_backup_folder_partial_and_html_hooks(tmp_path):
    import os

    allowed = tmp_path / '_worktrees'
    wt = allowed / 'card-463-464-painel'
    (wt / 'scripts').mkdir(parents=True)
    (wt / '.git').write_text('gitdir: ../.git/worktrees/card-463-464-painel', encoding='utf-8')
    (wt / 'scripts' / 'ci_local.py').write_text('# stub\n', encoding='utf-8')

    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'sup-state',
        session_checker=lambda: GuardResult('idle'),
        git_head_fn=lambda _: 'abc123456789',
    )

    def fake_cmd(args, cwd, timeout=30):
        if args[0] == 'git' and 'worktree' in args and 'list' in args:
            out = f'worktree {wt.as_posix()}\nHEAD abc1234567890000000000000000000000000000\nbranch refs/heads/orca/card-463-464-painel\n'
            return CmdResult(0, out, '')
        if args[0] == 'git' and 'log' in args:
            return CmdResult(0, 'Card 463/464: melhorias no painel\n', '')
        if args[0] == 'gh' and args[1:3] == ['pr', 'list']:
            return CmdResult(0, json.dumps([
                {'number': 610, 'title': 'Cards 463/464: worktrees e backup no painel', 'headRefName': 'orca/card-463-464-painel', 'state': 'OPEN'},
            ]), '')
        return CmdResult(1, '', 'nao simulado')

    gf = GitFlowService(default_worktree=wt, allowed_worktrees_root=allowed, supervisor=sup, run_cmd=fake_cmd)

    bak_dir = tmp_path / 'backups'
    bak_dir.mkdir()
    old_bak = bak_dir / 'TimeDeFora-sistema-20261219-090000.tdfbackup'
    new_bak = bak_dir / 'TimeDeFora-sistema-20261220-090000.tdfbackup'
    old_bak.write_bytes(b'old')
    new_bak.write_bytes(b'new')
    os.utime(old_bak, (1700000100, 1700000100))
    os.utime(new_bak, (1700000200, 1700000200))

    class FakeInstaller:
        def __init__(self, config, hooks=None):
            self.s = config
            self.header = {
                'mode': config.scope,
                'created': '2026-12-20T09:00:00-03:00',
                'files': 3,
                'partial': True,
                'missing': ['Chaves SSH: nada encontrado', 'Logins PSN: nada encontrado'],
            }
            self.packed = False
            self.newer_files = []
            self.newer_secrets = []

        def preflight(self):
            return None

        def save(self):
            self.s.missing.extend(['Chaves SSH: nada encontrado', 'Logins PSN: nada encontrado'])
            self.s.warnings.append('Backup PARCIAL: 2 parte(s) ficaram fora.')
            self.s.result = new_bak

        def steps(self):
            return [('Conferir', self.preflight)]

    bs = BackupService(
        FakeInstaller,
        lambda **kw: SimpleNamespace(**kw, missing=[], warnings=[], preserved_newer=[], report='', result=None),
        history_dir=tmp_path / 'bak-hist',
        session_checker=lambda: {'status': 'idle', 'reasons': []},
        in_test_mode=True,
    )

    srv = server.PainelServer(0, token='tok-463', test_supervisor=sup, git_flow=gf, backup_service=bs)
    t = threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    t.start()
    try:
        cookie = {'Cookie': 'painel=tok-463'}
        hdr = _csrf_headers(srv, token='tok-463')
        pwd = 'SenhaHttpCard464Segura!'

        # Card 463: /api/worktrees traz número/título do PR e número dos cards
        st_wt, body_wt = _request(srv, '/api/worktrees', cookie)
        d_wt = json.loads(body_wt)
        assert st_wt == 200 and d_wt['ok'] is True and len(d_wt['worktrees']) == 1
        w = d_wt['worktrees'][0]
        assert w['pr_numero'] == 610
        assert 'Cards 463/464' in w['pr_titulo']
        assert w['card_numero'] == '463/464'
        assert 'PR #610' in w['identificacao']

        # Card 464: criar retorna arquivo e lista partes ausentes no aviso parcial sem vazar senha
        st_cr, body_cr = _request(
            srv, '/api/backup/criar', hdr,
            json.dumps({'destino': str(bak_dir), 'raiz': str(tmp_path), 'senha': pwd, 'modo': 'sistema'}).encode(),
        )
        d_cr = json.loads(body_cr)
        assert st_cr == 200 and d_cr['ok'] is True and d_cr['parcial'] is True
        assert d_cr['arquivo'] == str(new_bak)
        assert 'Chaves SSH: nada encontrado' in d_cr['faltantes']
        assert any('Logins PSN: nada encontrado' in a for a in d_cr['avisos'])
        assert pwd not in body_cr.decode('utf-8')

        # Card 464: verificar/conferir/restaurar com pasta escolhem o .tdfbackup mais novo
        st_vf, body_vf = _request(
            srv, '/api/backup/verificar', hdr,
            json.dumps({'arquivo': str(bak_dir), 'raiz': str(tmp_path), 'senha': pwd, 'modo': 'sistema'}).encode(),
        )
        d_vf = json.loads(body_vf)
        assert st_vf == 200 and d_vf['ok'] is True and d_vf['resolvido_de_pasta'] is True
        assert d_vf['arquivo'] == str(new_bak)
        assert 'Chaves SSH: nada encontrado' in d_vf['faltantes']
        assert pwd not in body_vf.decode('utf-8')

        st_cf, body_cf = _request(
            srv, '/api/backup/conferir', hdr,
            json.dumps({'arquivo': str(bak_dir), 'raiz': str(tmp_path), 'senha': pwd, 'modo': 'sistema'}).encode(),
        )
        d_cf = json.loads(body_cf)
        assert st_cf == 200 and d_cf['ok'] is True and d_cf['plano_id'] and d_cf['resolvido_de_pasta'] is True
        assert d_cf['arquivo'] == str(new_bak)
        assert 'Chaves SSH: nada encontrado' in d_cf['faltantes']

        st_rs, body_rs = _request(
            srv, '/api/backup/restaurar', hdr,
            json.dumps({
                'arquivo': str(bak_dir), 'raiz': str(tmp_path), 'senha': pwd, 'modo': 'sistema',
                'confirmado': True, 'plano_id': d_cf['plano_id'],
            }).encode(),
        )
        d_rs = json.loads(body_rs)
        assert st_rs == 200 and d_rs['ok'] is True and d_rs['resolvido_de_pasta'] is True
        assert d_rs['arquivo'] == str(new_bak)
        assert pwd not in body_rs.decode('utf-8')
    finally:
        srv.shutdown()
        srv.server_close()

    # Contratos de UI para cards 463 e 464 no index.html
    html = (server.STATIC / 'index.html').read_text(encoding='utf-8')
    assert 'id="tst-worktree-id"' in html
    assert 'rotuloWorktree' in html
    assert 'preencherCaminhoBackupCriado' in html
    assert 'pintarFaltantesBackup' in html
    assert 'id="bak-criar-faltantes"' in html
    assert 'id="bak-verif-faltantes"' in html
    assert 'id="bak-plano-faltantes"' in html
    assert 'id="bak-restaurar-faltantes"' in html

