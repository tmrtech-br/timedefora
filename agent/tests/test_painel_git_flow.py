"""Testes unitários do fluxo Git, PR e GitHub Actions do painel (card 451)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from painel.git_flow import CmdResult, GitFlowService, _default_run_cmd, sanitize_remote_url, validate_new_branch_name


def _init_disposable_repo(tmp_path: Path) -> tuple[Path, Path]:
    """Cria um repositório remoto bare e um worktree descartável em tmp_path."""
    remote = tmp_path / 'remote.git'
    wt = tmp_path / '_worktrees' / 'wt-teste'
    remote.mkdir(parents=True)
    wt.mkdir(parents=True)
    subprocess.run(['git', 'init', '--bare', str(remote)], check=True, capture_output=True)
    subprocess.run(['git', 'init', '-b', 'main', str(wt)], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(wt), 'config', 'user.email', 'teste@local.invalid'], check=True)
    subprocess.run(['git', '-C', str(wt), 'config', 'user.name', 'Teste Local'], check=True)
    subprocess.run(['git', '-C', str(wt), 'remote', 'add', 'origin', str(remote)], check=True)
    (wt / 'scripts').mkdir()
    (wt / 'scripts' / 'ci_local.py').write_text('# stub\n', encoding='utf-8')
    subprocess.run(['git', '-C', str(wt), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(wt), 'commit', '-m', 'inicial'], check=True, capture_output=True)
    subprocess.run(['git', '-C', str(wt), 'push', '-u', 'origin', 'main'], check=True, capture_output=True)
    return wt, remote


class FakeSupervisor:
    def __init__(self, approved_commit: str | None = None):
        self.approved_commit = approved_commit

    def last_approved_run(self, repo_root, head_commit=None):
        if self.approved_commit and head_commit == self.approved_commit:
            return {'run_id': 'run-ok-1', 'aprovado': True, 'commit': head_commit}
        return None


def test_validate_branch_and_sanitize_url():
    assert validate_new_branch_name('fase4/googleai-451') == 'fase4/googleai-451'
    for bad in ('', 'main', 'MAIN', 'master', 'HEAD', '-flag', 'a..b', 'a b', 'foo.lock', 'a@{1}'):
        with pytest.raises(ValueError):
            validate_new_branch_name(bad)
    assert sanitize_remote_url('https://user:ghp_secret123@github.com/org/repo.git') == 'https://***@github.com/org/repo.git'


def test_production_path_is_blocked_on_all_operations(tmp_path):
    allowed = tmp_path / '_worktrees'
    allowed.mkdir()
    prod = tmp_path / 'locaplay'
    (prod / 'scripts').mkdir(parents=True)
    (prod / '.git').mkdir()
    (prod / 'scripts' / 'ci_local.py').write_text('# prod\n', encoding='utf-8')

    svc = GitFlowService(default_worktree=prod, allowed_worktrees_root=allowed)
    assert not svc.inspect()['ok']
    assert not svc.create_branch(str(prod), 'fase4/googleai-451')['ok']
    assert not svc.push_branch(str(prod))['ok']
    assert not svc.open_pr(str(prod), title='teste')['ok']


def test_real_disposable_repo_create_branch_and_push_without_force(tmp_path):
    wt, remote = _init_disposable_repo(tmp_path)
    allowed = tmp_path / '_worktrees'
    recorded_cmds: list[list[str]] = []
    gh_logged_in = {'ok': False}

    def runner(args: list[str], cwd: Path, timeout: int = 30) -> CmdResult:
        recorded_cmds.append(list(args))
        if args[0] == 'gh':
            if args[1:3] == ['auth', 'status']:
                return CmdResult(0, 'Logged in to github.com account devuser (keyring)', '') if gh_logged_in['ok'] else CmdResult(1, '', 'not logged in')
            return CmdResult(1, '', 'unexpected gh call')
        return _default_run_cmd(args, cwd, timeout)

    svc = GitFlowService(default_worktree=wt, allowed_worktrees_root=allowed, run_cmd=runner)

    # 1) Criar branch local funciona SEM login gh e recusa main ou branch duplicada
    assert not svc.create_branch(str(wt), 'main')['ok']
    created = svc.create_branch(str(wt), 'fase4/googleai-451')
    assert created['ok'] and created['branch'] == 'fase4/googleai-451'
    dup = svc.create_branch(str(wt), 'fase4/googleai-451')
    assert not dup['ok'] and 'já existe' in dup['mensagem']

    # 2) Push bloqueado com árvore suja
    (wt / 'novo.txt').write_text('alteracao\n', encoding='utf-8')
    dirty = svc.inspect(str(wt))
    assert dirty['ok'] and not dirty['arvore_limpa'] and len(dirty['arquivos_alterados']) == 1
    gh_logged_in['ok'] = True
    assert not svc.push_branch(str(wt))['ok']

    # 3) Commita arquivo e testa push bloqueado sem login gh
    subprocess.run(['git', '-C', str(wt), 'add', 'novo.txt'], check=True)
    subprocess.run(['git', '-C', str(wt), 'commit', '-m', 'alteracao'], check=True, capture_output=True)
    gh_logged_in['ok'] = False
    assert not svc.push_branch(str(wt))['ok']

    # 4) Com login gh existente, faz push real para o bare remoto sem --force
    gh_logged_in['ok'] = True
    pushed = svc.push_branch(str(wt))
    assert pushed['ok'] is True
    push_cmds = [c for c in recorded_cmds if 'push' in c]
    assert push_cmds and all('--force' not in c and '-f' not in c and '--force-with-lease' not in c for c in push_cmds)

    # Confirma branch criada no remoto descartável
    refs = subprocess.run(['git', '--git-dir', str(remote), 'branch'], capture_output=True, text=True, check=True)
    assert 'fase4/googleai-451' in refs.stdout


def test_push_and_pr_blocked_on_main(tmp_path):
    wt, _ = _init_disposable_repo(tmp_path)
    allowed = tmp_path / '_worktrees'

    def runner(args: list[str], cwd: Path, timeout: int = 30) -> CmdResult:
        if args[0] == 'gh':
            return CmdResult(0, 'Logged in to github.com account devuser', '')
        return _default_run_cmd(args, cwd, timeout)

    svc = GitFlowService(default_worktree=wt, allowed_worktrees_root=allowed, run_cmd=runner)
    r_push = svc.push_branch(str(wt))
    assert not r_push['ok'] and 'main' in r_push['mensagem']
    r_pr = svc.open_pr(str(wt), title='Alteracao', urgent=True, confirm_urgent=True, urgent_reason='motivo')
    assert not r_pr['ok'] and 'main' in r_pr['mensagem']


def test_open_pr_gate_requires_local_test_or_confirmed_urgent_and_never_labels_or_merges(tmp_path):
    wt, _ = _init_disposable_repo(tmp_path)
    allowed = tmp_path / '_worktrees'
    subprocess.run(['git', '-C', str(wt), 'checkout', '-b', 'fase4/googleai-451'], check=True, capture_output=True)
    head = subprocess.run(['git', '-C', str(wt), 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
    gh_calls: list[list[str]] = []

    def runner(args: list[str], cwd: Path, timeout: int = 30) -> CmdResult:
        if args[0] == 'gh':
            gh_calls.append(list(args))
            if args[1:3] == ['auth', 'status']:
                return CmdResult(0, 'Logged in to github.com account devuser', '')
            if args[1:3] == ['pr', 'create']:
                return CmdResult(0, 'https://github.com/tmrtech-br/timedefora/pull/999\n', '')
        return _default_run_cmd(args, cwd, timeout)

    # Sem teste local aprovado -> bloqueado
    sup = FakeSupervisor(approved_commit=None)
    svc = GitFlowService(default_worktree=wt, allowed_worktrees_root=allowed, supervisor=sup, run_cmd=runner)
    blocked = svc.open_pr(str(wt), title='Card 451: painel de testes')
    assert not blocked['ok'] and blocked.get('bloqueado') is True

    # Título [URGENTE] sem modo urgente -> bloqueado
    bad_urgent_title = svc.open_pr(str(wt), title='[URGENTE] algo')
    assert not bad_urgent_title['ok']

    # Urgente sem confirmação/motivo -> bloqueado
    assert not svc.open_pr(str(wt), title='Corrigir queda', urgent=True, confirm_urgent=False, urgent_reason='x')['ok']
    assert not svc.open_pr(str(wt), title='Corrigir queda', urgent=True, confirm_urgent=True, urgent_reason='')['ok']

    # Urgente confirmado -> abre PR com prefixo [URGENTE], sem etiquetas e sem merge
    ok_urg = svc.open_pr(
        str(wt), title='Restaurar acesso', urgent=True, confirm_urgent=True, urgent_reason='Site fora do ar'
    )
    assert ok_urg['ok'] and ok_urg['titulo'].startswith('[URGENTE]')
    assert ok_urg['url'].endswith('/999')

    # Com teste local aprovado -> abre PR normal, sem etiquetas e sem merge
    sup.approved_commit = head
    ok_norm = svc.open_pr(str(wt), title='Bloco 451/452: testes e backup')
    assert ok_norm['ok']

    pr_cmds = [c for c in gh_calls if c[1:3] == ['pr', 'create']]
    assert len(pr_cmds) == 2
    for cmd in pr_cmds:
        assert '--label' not in cmd and '-l' not in cmd
        assert '--auto' not in cmd
        assert 'merge' not in cmd


def test_actions_status_defaults_to_unavailable_and_parses_reliable_billing(tmp_path):
    wt, _ = _init_disposable_repo(tmp_path)
    allowed = tmp_path / '_worktrees'

    # 1) Erro de permissão / cobrança -> indisponível
    def runner_403(args, cwd, timeout=30):
        if args[0] == 'gh' and args[1:3] == ['auth', 'status']:
            return CmdResult(0, 'Logged in to github.com account devuser', '')
        if args[0] == 'gh' and args[1] == 'api':
            return CmdResult(1, '', 'HTTP 403')
        return _default_run_cmd(args, cwd, timeout)

    s1 = GitFlowService(default_worktree=wt, allowed_worktrees_root=allowed, run_cmd=runner_403).actions_status(str(wt))
    assert s1['ok'] and s1['disponivel'] is False and 'indisponível' in s1['rotulo']

    # 2) Resposta confiável com franquia e uso -> estimativa
    def runner_ok(args, cwd, timeout=30):
        if args[0] == 'gh' and args[1:3] == ['auth', 'status']:
            return CmdResult(0, 'Logged in to github.com account devuser', '')
        if args[0] == 'gh' and args[1] == 'api':
            return CmdResult(0, json.dumps({'included_minutes': 2000, 'total_minutes_used': 350}), '')
        return _default_run_cmd(args, cwd, timeout)

    s2 = GitFlowService(default_worktree=wt, allowed_worktrees_root=allowed, run_cmd=runner_ok).actions_status(str(wt))
    assert s2['ok'] and s2['disponivel'] is True and s2['minutos_restantes'] == 1650


def test_card461_list_worktrees_excludes_production_prunable_bare_and_outside_paths(tmp_path):
    allowed = tmp_path / '_worktrees'
    prod = tmp_path / 'locaplay'
    wt_beta = allowed / 'wt-beta'
    wt_alpha = allowed / 'wt-alpha'
    wt_no_script = allowed / 'wt-sem-script'
    outside = tmp_path / 'outro'

    for folder in (prod, wt_beta, wt_alpha, outside):
        (folder / 'scripts').mkdir(parents=True)
        (folder / '.git').write_text('gitdir: ../.git/worktrees/x\n', encoding='utf-8')
        (folder / 'scripts' / 'ci_local.py').write_text('# stub\n', encoding='utf-8')
    wt_no_script.mkdir(parents=True)
    (wt_no_script / '.git').write_text('gitdir: ../.git/worktrees/y\n', encoding='utf-8')

    porcelain = '\n'.join([
        f'worktree {prod.as_posix()}',
        'HEAD 1111111111111111111111111111111111111111',
        'branch refs/heads/main',
        '',
        f'worktree {wt_beta.as_posix()}',
        'HEAD 2222222222222222222222222222222222222222',
        'branch refs/heads/fase1/googleai-461',
        '',
        f'worktree {wt_alpha.as_posix()}',
        'HEAD 3333333333333333333333333333333333333333',
        'detached',
        '',
        f'worktree {wt_no_script.as_posix()}',
        'HEAD 4444444444444444444444444444444444444444',
        'branch refs/heads/orca/sem-script',
        '',
        f'worktree {outside.as_posix()}',
        'HEAD 5555555555555555555555555555555555555555',
        'branch refs/heads/fora',
        '',
        f'worktree {(allowed / "wt-prunable").as_posix()}',
        'HEAD 6666666666666666666666666666666666666666',
        'branch refs/heads/orca/prunable',
        'prunable gitdir file points to non-existent location',
        '',
    ])

    def runner(args, cwd, timeout=30):
        if args[0] == 'git' and 'worktree' in args and 'list' in args:
            return CmdResult(0, porcelain, '')
        return CmdResult(1, '', 'unexpected')

    svc = GitFlowService(default_worktree=prod, allowed_worktrees_root=allowed, run_cmd=runner)
    res = svc.list_worktrees()
    assert res['ok'] is True
    nomes = [w['nome'] for w in res['worktrees']]
    assert nomes == ['wt-alpha', 'wt-beta']
    assert all('locaplay' not in w['caminho'].lower() for w in res['worktrees'])
    assert res['worktrees'][0]['detached'] is True
    assert res['worktrees'][1]['branch'] == 'fase1/googleai-461'


def test_card461_inspect_autofills_editable_suggestions_never_main_and_read_only(tmp_path):
    wt, _ = _init_disposable_repo(tmp_path)
    allowed = tmp_path / '_worktrees'
    recorded: list[list[str]] = []

    def runner(args, cwd, timeout=30):
        recorded.append(list(args))
        if args[0] == 'gh' and args[1:3] == ['auth', 'status']:
            return CmdResult(0, 'Logged in to github.com account devuser', '')
        return _default_run_cmd(args, cwd, timeout)

    svc = GitFlowService(default_worktree=wt, allowed_worktrees_root=allowed, run_cmd=runner)

    # Em main: sugestao de branch nunca pode ser main e nunca faz escrita git/gh
    info_main = svc.inspect(str(wt))
    assert info_main['ok'] is True
    sug_main = info_main['sugestao']
    assert validate_new_branch_name(sug_main['branch']) == sug_main['branch']
    assert sug_main['branch'].lower() != 'main'
    assert sug_main['titulo'] and not sug_main['titulo'].upper().startswith('[URGENTE]')
    assert sug_main['resumo']
    assert all(cmd[0] != 'gh' or cmd[1:3] == ['auth', 'status'] for cmd in recorded)
    assert all('push' not in cmd and 'checkout' not in cmd for cmd in recorded)

    # Em branch de feature com commit: sugere branch nova nao existente, titulo do commit (sem [URGENTE]) e resumo redigido
    subprocess.run(['git', '-C', str(wt), 'checkout', '-b', 'fase1/googleai-461'], check=True, capture_output=True)
    (wt / 'painel_ui.txt').write_text('ok\n', encoding='utf-8')
    subprocess.run(['git', '-C', str(wt), 'add', 'painel_ui.txt'], check=True)
    subprocess.run(['git', '-C', str(wt), 'commit', '-m', '[URGENTE] Card 461: ajusta menu testes token=segredoSuper123'], check=True, capture_output=True)

    info_feat = svc.inspect(str(wt))
    sug_feat = info_feat['sugestao']
    assert validate_new_branch_name(sug_feat['branch']) == sug_feat['branch']
    assert sug_feat['branch'] != 'fase1/googleai-461'
    assert not sug_feat['titulo'].upper().startswith('[URGENTE]')
    assert 'Card 461' in sug_feat['titulo']
    assert 'segredoSuper123' not in sug_feat['titulo']
    assert 'segredoSuper123' not in sug_feat['resumo']
    assert 'painel_ui.txt' in sug_feat['resumo']


def test_card461_actions_status_explains_public_repo_free_and_billing_without_tokens(tmp_path):
    wt, _ = _init_disposable_repo(tmp_path)
    allowed = tmp_path / '_worktrees'

    def runner_public(args, cwd, timeout=30):
        if args[0] == 'gh' and args[1:3] == ['auth', 'status']:
            return CmdResult(0, 'Logged in to github.com account devuser', '')
        if args[0] == 'gh' and args[1] == 'api':
            return CmdResult(1, '', 'HTTP 403')
        if args[0] == 'gh' and args[1:3] == ['repo', 'view']:
            return CmdResult(0, json.dumps({'isPrivate': False}), '')
        return _default_run_cmd(args, cwd, timeout)

    pub = GitFlowService(default_worktree=wt, allowed_worktrees_root=allowed, run_cmd=runner_public).actions_status(str(wt))
    assert pub['ok'] is True
    assert pub['disponivel'] is False
    assert pub['publico'] is True and pub['nao_aplicavel'] is True
    assert 'gratuito' in pub['detalhe'].lower() and 'público' in pub['detalhe'].lower()

    def runner_private_403(args, cwd, timeout=30):
        if args[0] == 'gh' and args[1:3] == ['auth', 'status']:
            return CmdResult(0, 'Logged in to github.com account devuser', '')
        if args[0] == 'gh' and args[1] == 'api':
            return CmdResult(1, '', 'HTTP 403')
        if args[0] == 'gh' and args[1:3] == ['repo', 'view']:
            return CmdResult(0, json.dumps({'isPrivate': True}), '')
        return _default_run_cmd(args, cwd, timeout)

    priv = GitFlowService(default_worktree=wt, allowed_worktrees_root=allowed, run_cmd=runner_private_403).actions_status(str(wt))
    assert priv['ok'] is True
    assert priv['disponivel'] is False and priv['publico'] is False and priv['nao_aplicavel'] is False
    assert 'cobrança' in priv['detalhe'].lower() and 'público' in priv['detalhe'].lower()
    assert 'billing' in priv['como_obter'].lower() and 'token' not in priv['como_obter'].lower()
