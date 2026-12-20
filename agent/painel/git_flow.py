"""Fluxo Git, PR e status de GitHub Actions do painel (card 451).

Regras de segurança:
- Usa exclusivamente o login `gh` já existente na máquina (nunca recebe, grava ou registra tokens).
- Antes de qualquer escrita, expõe repositório, worktree, branch base, destino, arquivos e status.
- Bloqueia pasta de produção (`locaplay`), branch `main`/`master`, árvore suja em push/PR e force-push.
- Cria apenas branch nova (`git checkout -b`), nunca sobrescreve branch existente.
- Sem merge e sem aplicação de etiquetas pelo painel.
- Abrir PR exige teste local aprovado para o commit atual, salvo URGENTE explicitamente confirmado.
- Minutos de GitHub Actions mostram `indisponível` quando franquia/uso confiáveis não puderem ser lidos.
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import logs
from .test_supervisor import DEFAULT_WORKTREES_ROOT, NO_WINDOW, validate_worktree

FORBIDDEN_BRANCHES = frozenset({'main', 'master', 'head', 'origin/main', 'origin/master'})
BRANCH_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/\-]{1,80}$')
URL_CRED_RE = re.compile(r'(https?://)[^/@\s]+@', re.I)


@dataclass
class CmdResult:
    returncode: int
    stdout: str
    stderr: str


def _default_run_cmd(args: list[str], cwd: Path, timeout: int = 30) -> CmdResult:
    try:
        proc = subprocess.run(
            args,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=timeout,
            creationflags=NO_WINDOW,
        )
        return CmdResult(proc.returncode, proc.stdout or '', proc.stderr or '')
    except FileNotFoundError:
        return CmdResult(127, '', 'Ferramenta não encontrada.')
    except subprocess.TimeoutExpired:
        return CmdResult(124, '', 'Tempo esgotado.')
    except OSError:
        return CmdResult(126, '', 'Falha ao executar comando.')


def sanitize_remote_url(url: str) -> str:
    cleaned = URL_CRED_RE.sub(r'\1***@', (url or '').strip())
    return logs.redact(cleaned)


def validate_new_branch_name(name: str) -> str:
    branch = str(name or '').strip()
    if not branch:
        raise ValueError('Informe o nome da nova branch.')
    if branch.lower() in FORBIDDEN_BRANCHES:
        raise ValueError('Não é permitido usar main/master como branch de trabalho.')
    if not BRANCH_RE.fullmatch(branch):
        raise ValueError('Nome de branch inválido. Use apenas letras, números, ponto, hífen, sublinhado ou barra.')
    if '..' in branch or '@{' in branch or '//' in branch or branch.endswith(('/', '.', '.lock')) or branch.startswith('-'):
        raise ValueError('Nome de branch inválido.')
    return branch


class GitFlowService:
    def __init__(
        self,
        *,
        default_worktree: Path | None = None,
        allowed_worktrees_root: Path | None = None,
        supervisor=None,
        run_cmd: Callable[[list[str], Path, int], CmdResult] = _default_run_cmd,
    ):
        self.default_worktree = default_worktree or Path(__file__).resolve().parents[2]
        self.allowed_worktrees_root = Path(allowed_worktrees_root) if allowed_worktrees_root is not None else DEFAULT_WORKTREES_ROOT
        self._supervisor = supervisor
        self._run_cmd = run_cmd

    def _resolve_wt(self, worktree: str | None) -> Path:
        target = worktree if worktree is not None and str(worktree).strip() else str(self.default_worktree)
        return validate_worktree(target, allowed_root=self.allowed_worktrees_root)

    def _git(self, wt: Path, *args: str, timeout: int = 20) -> CmdResult:
        return self._run_cmd(['git', '-C', str(wt), *args], wt, timeout)

    def _gh(self, wt: Path, *args: str, timeout: int = 20) -> CmdResult:
        return self._run_cmd(['gh', *args], wt, timeout)

    def _gh_auth(self, wt: Path) -> tuple[bool, str]:
        res = self._gh(wt, 'auth', 'status', timeout=10)
        if res.returncode != 0:
            return False, ''
        combined = f'{res.stdout}\n{res.stderr}'
        match = re.search(r'Logged in to [^\s]+ account ([^\s(]+)', combined)
        if not match:
            match = re.search(r'account\s+([A-Za-z0-9_\-]+)', combined)
        account = match.group(1) if match else 'autenticado'
        return True, logs.redact(account)[:80]

    def _porcelain_files(self, wt: Path) -> list[dict]:
        res = self._git(wt, 'status', '--porcelain=v1')
        if res.returncode != 0:
            return []
        files = []
        for raw in res.stdout.splitlines():
            if len(raw) < 4:
                continue
            code = raw[:2]
            path_txt = raw[3:].strip()
            files.append({'status': code.strip() or '?', 'caminho': logs.redact(path_txt)[:260]})
        return files

    def _branch_files(self, wt: Path, base: str = 'main') -> list[str]:
        for ref in (f'origin/{base}', base):
            res = self._git(wt, 'diff', '--name-only', f'{ref}...HEAD')
            if res.returncode == 0:
                return [logs.redact(ln.strip())[:260] for ln in res.stdout.splitlines() if ln.strip()][:200]
        return []

    def inspect(self, worktree: str | None = None) -> dict:
        try:
            wt = self._resolve_wt(worktree)
        except ValueError as exc:
            return {'ok': False, 'mensagem': str(exc)}

        branch_res = self._git(wt, 'rev-parse', '--abbrev-ref', 'HEAD')
        head_res = self._git(wt, 'rev-parse', 'HEAD')
        remote_res = self._git(wt, 'remote', 'get-url', 'origin')
        if branch_res.returncode != 0 or head_res.returncode != 0:
            return {'ok': False, 'mensagem': 'Não foi possível ler o estado Git do worktree.'}

        branch = branch_res.stdout.strip()
        commit = head_res.stdout.strip()
        destino = sanitize_remote_url(remote_res.stdout) if remote_res.returncode == 0 else ''
        alterados = self._porcelain_files(wt)
        arquivos_branch = self._branch_files(wt, 'main')
        gh_ok, gh_conta = self._gh_auth(wt)

        approved_run = None
        if self._supervisor is not None and commit:
            approved_run = self._supervisor.last_approved_run(wt, commit)

        return {
            'ok': True,
            'repositorio': wt.name,
            'worktree': str(wt),
            'branch_atual': branch,
            'branch_base': 'main',
            'destino': destino,
            'commit': commit[:12],
            'commit_completo': commit,
            'arquivos_alterados': alterados,
            'arquivos_branch': arquivos_branch,
            'arvore_limpa': len(alterados) == 0,
            'em_main': branch.lower() in FORBIDDEN_BRANCHES,
            'gh_autenticado': gh_ok,
            'gh_conta': gh_conta,
            'teste_local_aprovado': approved_run is not None,
            'teste_local_run_id': approved_run.get('run_id', '') if approved_run else '',
        }

    def create_branch(self, worktree: str | None, branch_name: str) -> dict:
        """Cria apenas uma branch local nova (não exige login no GitHub)."""
        try:
            wt = self._resolve_wt(worktree)
            branch = validate_new_branch_name(branch_name)
        except ValueError as exc:
            return {'ok': False, 'mensagem': str(exc)}

        exists = self._git(wt, 'show-ref', '--verify', f'refs/heads/{branch}')
        if exists.returncode == 0:
            return {'ok': False, 'mensagem': f'A branch "{branch}" já existe. Escolha um nome novo.'}

        res = self._git(wt, 'checkout', '-b', branch)
        if res.returncode != 0:
            return {'ok': False, 'mensagem': 'Não foi possível criar a nova branch local.'}

        info = self.inspect(str(wt))
        return {'ok': True, 'branch': branch, 'mensagem': f'Branch nova "{branch}" criada.', 'estado': info}

    def push_branch(self, worktree: str | None = None) -> dict:
        """Envia a branch atual ao remoto sem force-push, nunca a partir da main."""
        try:
            wt = self._resolve_wt(worktree)
        except ValueError as exc:
            return {'ok': False, 'mensagem': str(exc)}

        info = self.inspect(str(wt))
        if not info.get('ok'):
            return info
        branch = info['branch_atual']
        if not branch or branch.lower() in FORBIDDEN_BRANCHES:
            return {'ok': False, 'mensagem': 'Envio recusado: crie e use uma branch nova (nunca main/master ou HEAD destacado).'}
        if not info['arvore_limpa']:
            return {'ok': False, 'mensagem': 'Há arquivos não commitados no worktree. Revise e finalize os commits antes de enviar.'}
        if not info['destino']:
            return {'ok': False, 'mensagem': 'Remoto "origin" não configurado neste worktree.'}
        if not info['gh_autenticado']:
            return {'ok': False, 'mensagem': 'Login do GitHub CLI (gh) não encontrado. Execute "gh auth login" no terminal.'}

        # Nunca usa --force, --force-with-lease ou refspec com '+'
        res = self._git(wt, 'push', '-u', 'origin', branch, timeout=60)
        if res.returncode != 0:
            detail = logs.redact((res.stderr or res.stdout).strip())[:240]
            return {'ok': False, 'mensagem': f'Falha ao enviar branch ao GitHub: {detail or "verifique permissões e conexão."}'}

        return {
            'ok': True,
            'branch': branch,
            'destino': info['destino'],
            'mensagem': f'Branch "{branch}" enviada para {info["destino"]}.',
            'estado': self.inspect(str(wt)),
        }

    def open_pr(
        self,
        worktree: str | None,
        *,
        title: str,
        body: str = '',
        urgent: bool = False,
        confirm_urgent: bool = False,
        urgent_reason: str = '',
    ) -> dict:
        """Abre PR usando login `gh` existente, sem merge e sem etiquetas.

        Exige teste local aprovado para o commit atual, salvo URGENTE explicitamente confirmado.
        """
        try:
            wt = self._resolve_wt(worktree)
        except ValueError as exc:
            return {'ok': False, 'mensagem': str(exc)}

        info = self.inspect(str(wt))
        if not info.get('ok'):
            return info
        branch = info['branch_atual']
        if not branch or branch.lower() in FORBIDDEN_BRANCHES:
            return {'ok': False, 'mensagem': 'PR recusado: crie e use uma branch nova (nunca main/master).'}
        if not info['arvore_limpa']:
            return {'ok': False, 'mensagem': 'Há alterações não commitadas no worktree. Faça commit antes de abrir PR.'}

        clean_title = str(title or '').strip()
        if not clean_title:
            return {'ok': False, 'mensagem': 'Informe um título para o Pull Request.'}
        if clean_title.startswith('-'):
            return {'ok': False, 'mensagem': 'Título inválido para o Pull Request.'}

        if urgent:
            clean_reason = str(urgent_reason or '').strip()
            if not confirm_urgent or not clean_reason:
                return {
                    'ok': False,
                    'mensagem': 'PR urgente exige confirmação explícita e motivo sucinto (sem detalhes exploráveis).',
                }
            if not clean_title.upper().startswith('[URGENTE]'):
                clean_title = f'[URGENTE] {clean_title}'
        else:
            if clean_title.upper().startswith('[URGENTE]'):
                return {
                    'ok': False,
                    'mensagem': 'Para usar [URGENTE], marque explicitamente o modo urgente e informe o motivo.',
                }
            if not info['teste_local_aprovado']:
                return {
                    'ok': False,
                    'bloqueado': True,
                    'mensagem': 'Abrir PR exige aprovação nos testes locais para o commit atual (salvo caso urgente confirmado).',
                }

        if not info['gh_autenticado']:
            return {'ok': False, 'mensagem': 'Login do GitHub CLI (gh) não encontrado. Execute "gh auth login" no terminal.'}

        clean_body = str(body or '').strip()
        if urgent:
            urgent_note = f'Motivo urgente: {urgent_reason.strip()}'
            clean_body = f'{urgent_note}\n\n{clean_body}'.strip() if clean_body else urgent_note

        # Sem --label, sem --auto, sem merge!
        res = self._gh(
            wt, 'pr', 'create',
            '--base', 'main',
            '--head', branch,
            '--title', clean_title,
            '--body', clean_body or 'Alterações validadas localmente pelo painel Time de Fora.',
            timeout=60,
        )
        if res.returncode != 0:
            detail = logs.redact((res.stderr or res.stdout).strip())[:240]
            return {'ok': False, 'mensagem': f'Não foi possível abrir o PR: {detail or "verifique permissões no GitHub."}'}

        url = ''
        for line in res.stdout.splitlines():
            line = line.strip()
            if line.startswith('https://'):
                url = line
                break
        return {
            'ok': True,
            'url': url,
            'branch': branch,
            'titulo': clean_title,
            'mensagem': 'Pull Request aberto.' + (f' {url}' if url else ''),
        }

    def actions_status(self, worktree: str | None = None) -> dict:
        """Consulta conservadora de minutos do GitHub Actions; retorna indisponível se não confiável."""
        fallback = {
            'ok': True,
            'disponivel': False,
            'rotulo': 'Minutos restantes: indisponível',
            'detalhe': 'Depende do acesso à cobrança e do plano da conta.',
            'fonte': '',
        }
        try:
            wt = self._resolve_wt(worktree)
        except ValueError:
            return fallback

        gh_ok, gh_conta = self._gh_auth(wt)
        if not gh_ok or not gh_conta or gh_conta == 'autenticado':
            return fallback

        # Tenta apenas leitura no endpoint de cobrança do usuário autenticado (sem pedir privilégios extras).
        res = self._gh(wt, 'api', f'users/{gh_conta}/settings/billing/actions', timeout=10)
        if res.returncode != 0:
            return fallback
        try:
            data = json.loads(res.stdout)
        except ValueError:
            return fallback
        if not isinstance(data, dict):
            return fallback
        included = data.get('included_minutes')
        used = data.get('total_minutes_used')
        if not isinstance(included, (int, float)) or not isinstance(used, (int, float)) or included <= 0:
            return fallback
        remaining = max(0, int(included - used))
        return {
            'ok': True,
            'disponivel': True,
            'minutos_restantes': remaining,
            'minutos_usados': int(used),
            'minutos_incluidos': int(included),
            'rotulo': f'Minutos restantes: ~{remaining} de {int(included)}',
            'detalhe': f'Estimativa da conta {gh_conta} (multiplicadores de runner e ciclo variam por plano).',
            'fonte': f'users/{gh_conta}/settings/billing/actions',
        }
