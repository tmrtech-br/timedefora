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
CARD_NUM_RE = re.compile(r'(?:card[-_\s]*|fase\d+/[a-z]+-)(\d{2,5})\b', re.I)
CARD_GROUP_RE = re.compile(
    r'(?:(?<![A-Za-z0-9])cards?[-_\s#]*|(?<![A-Za-z0-9])fase\d+/[a-z]+-)'
    r'(\d{2,5}(?![A-Za-z0-9])(?:(?:[-_/,+]+|\s*[/,+]\s*|\s+e\s+)\d{2,5}(?![A-Za-z0-9]))*)',
    re.I,
)


def _is_year_token(token: str) -> bool:
    return len(token) == 4 and 2020 <= int(token) <= 2039


def extract_card_numbers(*sources: str) -> list[str]:
    """Extrai números de card da primeira fonte válida (nunca une fontes distintas)."""
    for src in sources:
        if not src:
            continue
        found: list[str] = []
        for match in CARD_GROUP_RE.finditer(src):
            tokens = re.findall(r'\d{2,5}', match.group(1))
            for idx, num in enumerate(tokens):
                if idx > 0 and _is_year_token(num):
                    break
                if num not in found:
                    found.append(num)
        if found:
            return found
    return []


def _format_worktree_identity(
    *,
    branch: str,
    detached: bool,
    wt_name: str,
    pr_info: dict | None,
    commit_subject: str,
    own_commit_subject: str = '',
) -> dict:
    """Monta identificação legível (card/PR ou fallback branch + último commit).

    O número do card vem de uma única fonte na ordem: branch, nome do worktree,
    título do PR ou commit próprio da worktree (fora da main). Commits herdados
    da main aparecem apenas como assunto de apoio, nunca como selo de card.
    """
    pr_num = pr_info.get('numero') if pr_info else None
    pr_title = (pr_info.get('titulo') or '').strip() if pr_info else ''
    pr_state = (pr_info.get('estado') or '').strip() if pr_info else ''
    card_nums = extract_card_numbers(branch, wt_name, pr_title, own_commit_subject)
    card_num_str = '/'.join(card_nums)
    card_prefix = (
        f'Card {card_nums[0]}' if len(card_nums) == 1
        else (f'Cards {card_num_str}' if card_nums else '')
    )
    br_label = branch if branch else ('HEAD destacado' if detached else 'sem branch')

    if isinstance(pr_num, int) and not isinstance(pr_num, bool):
        pr_label = f'PR #{pr_num}: {pr_title}' if pr_title else f'PR #{pr_num}'
        if card_prefix and not all(num in pr_title for num in card_nums):
            ident = f'{card_prefix} · {pr_label}'
        else:
            ident = pr_label
        fonte = 'pr'
    elif card_prefix:
        if commit_subject:
            has_card_in_subj = all(num in commit_subject for num in card_nums) and bool(
                re.search(r'(?<![A-Za-z0-9])cards?(?![A-Za-z0-9])', commit_subject, re.I)
            )
            if has_card_in_subj:
                ident = f'{commit_subject} ({br_label})'
            else:
                ident = f'{card_prefix} · {br_label} — {commit_subject}'
        else:
            ident = f'{card_prefix} · {br_label}'
        fonte = 'card'
    elif commit_subject:
        ident = f'{br_label} — {commit_subject}'
        fonte = 'commit'
    else:
        ident = br_label
        fonte = 'branch'

    return {
        'pr_numero': pr_num if isinstance(pr_num, int) and not isinstance(pr_num, bool) else None,
        'pr_titulo': pr_title,
        'pr_estado': pr_state,
        'card_numero': card_num_str,
        'ultimo_commit': commit_subject,
        'identificacao': logs.redact(ident)[:200],
        'identificacao_fonte': fonte,
    }


def parse_git_worktree_list(output: str) -> list[dict]:
    """Interpreta a saída de `git worktree list --porcelain`."""
    entries: list[dict] = []
    current: dict | None = None
    for raw_line in (output or '').splitlines():
        line = raw_line.strip()
        if not line:
            if current and current.get('caminho'):
                entries.append(current)
            current = None
            continue
        if line.startswith('worktree '):
            if current and current.get('caminho'):
                entries.append(current)
            current = {
                'caminho': line[len('worktree '):].strip(),
                'commit': '',
                'branch': '',
                'detached': False,
                'bare': False,
                'prunable': False,
            }
            continue
        if current is None:
            continue
        if line.startswith('HEAD '):
            current['commit'] = line[len('HEAD '):].strip()
        elif line.startswith('branch '):
            ref = line[len('branch '):].strip()
            current['branch'] = ref[len('refs/heads/'):] if ref.startswith('refs/heads/') else ref
        elif line == 'detached':
            current['detached'] = True
        elif line == 'bare':
            current['bare'] = True
        elif line == 'prunable' or line.startswith('prunable '):
            current['prunable'] = True
    if current and current.get('caminho'):
        entries.append(current)
    return entries


def _slugify_branch_part(text: str) -> str:
    cleaned = re.sub(r'[^A-Za-z0-9._\-]+', '-', (text or '').strip())
    cleaned = re.sub(r'-{2,}', '-', cleaned).strip('.-/')
    if not cleaned:
        return 'alteracoes'
    if cleaned.lower() in FORBIDDEN_BRANCHES:
        return 'alteracoes'
    return cleaned[:48]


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

    def _branch_commits(self, wt: Path, base: str = 'main') -> list[str]:
        for ref in (f'origin/{base}', base):
            res = self._git(wt, 'log', '--format=%s', '-n', '10', f'{ref}..HEAD')
            if res.returncode == 0:
                commits = [logs.redact(ln.strip())[:160] for ln in res.stdout.splitlines() if ln.strip()]
                if commits:
                    return commits
        res = self._git(wt, 'log', '-1', '--format=%s')
        if res.returncode == 0:
            subj = logs.redact(res.stdout.strip())[:160]
            return [subj] if subj else []
        return []

    def _branch_exists(self, wt: Path, branch_name: str) -> bool:
        res = self._git(wt, 'show-ref', '--verify', f'refs/heads/{branch_name}')
        return res.returncode == 0

    def _suggest_fields(
        self,
        wt: Path,
        branch_atual: str,
        commits: list[str],
        alterados: list[dict],
        arquivos_branch: list[str],
    ) -> dict[str, str]:
        """Sugere nova branch (nunca main), título e resumo editáveis apenas via leitura local."""
        card_match = CARD_NUM_RE.search(branch_atual) or (CARD_NUM_RE.search(commits[0]) if commits else None)
        slug_wt = _slugify_branch_part(wt.name)
        cur_low = (branch_atual or '').strip().lower()
        if not cur_low or cur_low in FORBIDDEN_BRANCHES or cur_low.startswith('orca/'):
            if card_match:
                base_branch = f'fase1/googleai-{card_match.group(1)}'
            else:
                base_branch = f'trabalho/{slug_wt}'
        else:
            safe_cur = re.sub(r'[^A-Za-z0-9._/\-]+', '-', branch_atual.strip()).strip('.-/')
            safe_cur = re.sub(r'/{2,}', '/', safe_cur)
            base_branch = f'{safe_cur[:64]}-v2' if safe_cur and safe_cur.lower() not in FORBIDDEN_BRANCHES else f'trabalho/{slug_wt}'

        suggested_branch = base_branch
        try:
            suggested_branch = validate_new_branch_name(suggested_branch)
        except ValueError:
            suggested_branch = f'trabalho/{slug_wt}'

        if self._branch_exists(wt, suggested_branch):
            for idx in range(2, 20):
                cand = f'{suggested_branch[:74]}-{idx}'
                try:
                    cand = validate_new_branch_name(cand)
                except ValueError:
                    continue
                if not self._branch_exists(wt, cand):
                    suggested_branch = cand
                    break

        # Título editável (nunca inicia com [URGENTE] nem com '-')
        raw_title = ''
        if commits:
            raw_title = re.sub(r'^\[URGENTE\]\s*', '', commits[0], flags=re.I).lstrip('-').strip()
        if not raw_title:
            if cur_low and cur_low not in FORBIDDEN_BRANCHES and not cur_low.startswith('orca/'):
                raw_title = f'Alterações da branch {branch_atual}'
            else:
                raw_title = f'Alterações do worktree {wt.name}'
        suggested_title = logs.redact(raw_title)[:120]

        # Resumo conciso e editável (sem detalhes exploráveis)
        all_files: list[str] = []
        for item in alterados:
            name = Path(str(item.get('caminho') or '')).name
            if name and name not in all_files:
                all_files.append(name)
        for fpath in arquivos_branch:
            name = Path(fpath).name
            if name and name not in all_files:
                all_files.append(name)
        sample_files = ', '.join(all_files[:4]) + ('…' if len(all_files) > 4 else '')

        if commits:
            top_commits = '; '.join(commits[:2])
            if all_files:
                raw_summary = f'{len(commits)} commit(s) na branch ({len(all_files)} arquivo(s): {sample_files}). {top_commits}.'
            else:
                raw_summary = f'{len(commits)} commit(s) na branch: {top_commits}.'
        elif all_files:
            raw_summary = f'{len(all_files)} arquivo(s) alterado(s) em {wt.name}: {sample_files}.'
        else:
            raw_summary = f'Alterações preparadas no worktree {wt.name} (branch {branch_atual or "sem branch"}).'

        return {
            'branch': suggested_branch,
            'titulo': suggested_title,
            'resumo': logs.redact(raw_summary)[:280],
        }

    def _last_commit_subject(self, wt: Path) -> str:
        """Lê apenas o assunto do último commit local (somente leitura)."""
        res = self._git(wt, 'log', '-1', '--format=%s', timeout=5)
        if res.returncode != 0:
            return ''
        return logs.redact(res.stdout.strip())[:160]

    def _own_commit_subject(self, wt: Path, base: str = 'main') -> str:
        """Lê o assunto do último commit próprio da worktree (fora de origin/main ou main)."""
        for ref in (f'origin/{base}', base):
            count_res = self._git(wt, 'rev-list', '--count', f'{ref}..HEAD', timeout=5)
            if count_res.returncode != 0:
                continue
            try:
                count = int((count_res.stdout or '').strip() or '0')
            except ValueError:
                return ''
            if count <= 0:
                return ''
            subj_res = self._git(wt, 'log', '-1', '--format=%s', f'{ref}..HEAD', timeout=5)
            if subj_res.returncode == 0:
                return logs.redact(subj_res.stdout.strip())[:160]
            return ''
        return ''

    def _list_prs_by_branch(self, wt: Path) -> dict[str, dict]:
        """Consulta PRs somente leitura usando login `gh` já existente (nunca lê/grava token)."""
        res = self._gh(
            wt, 'pr', 'list',
            '--state', 'all',
            '--limit', '100',
            '--json', 'number,title,headRefName,state,isCrossRepository',
            timeout=8,
        )
        if res.returncode != 0:
            return {}
        try:
            data = json.loads(res.stdout)
        except ValueError:
            return {}
        if not isinstance(data, list):
            return {}
        priority = {'OPEN': 3, 'MERGED': 2, 'CLOSED': 1}
        by_branch: dict[str, dict] = {}
        for item in data:
            if not isinstance(item, dict):
                continue
            if item.get('isCrossRepository') is True:
                continue
            head = str(item.get('headRefName') or '').strip()
            number = item.get('number')
            title = logs.redact(str(item.get('title') or '').strip())[:140]
            state = str(item.get('state') or '').strip().upper()
            if not head or not isinstance(number, int) or isinstance(number, bool):
                continue
            cand = {'numero': number, 'titulo': title, 'estado': state}
            prev = by_branch.get(head)
            if prev is None or (priority.get(state, 0), number) > (priority.get(prev['estado'], 0), prev['numero']):
                by_branch[head] = cand
        return by_branch

    def list_worktrees(self) -> dict:
        """Lista os worktrees Git existentes permitidos (nunca a pasta de produção locaplay)."""
        probe_dir = self.default_worktree
        if not probe_dir.is_dir():
            if self.allowed_worktrees_root.is_dir():
                probe_dir = self.allowed_worktrees_root
            else:
                return {
                    'ok': False,
                    'worktrees': [],
                    'pasta_raiz': str(self.allowed_worktrees_root),
                    'mensagem': 'Pasta de worktrees indisponível.',
                }

        res = self._git(probe_dir, 'worktree', 'list', '--porcelain', timeout=15)
        if res.returncode != 0:
            return {
                'ok': False,
                'worktrees': [],
                'pasta_raiz': str(self.allowed_worktrees_root),
                'mensagem': 'Não foi possível consultar git worktree list.',
            }

        raw_valid: list[tuple[Path, dict]] = []
        seen: set[str] = set()
        for entry in parse_git_worktree_list(res.stdout):
            if entry.get('bare') or entry.get('prunable'):
                continue
            raw_path = entry.get('caminho') or ''
            try:
                resolved = validate_worktree(raw_path, allowed_root=self.allowed_worktrees_root)
            except ValueError:
                continue
            key = str(resolved).casefold()
            if key in seen:
                continue
            seen.add(key)
            raw_valid.append((resolved, entry))

        has_feature_branch = any(
            (entry.get('branch') or '').strip().lower() not in ('', *FORBIDDEN_BRANCHES)
            for _, entry in raw_valid
        )
        prs_by_branch = self._list_prs_by_branch(raw_valid[0][0]) if (raw_valid and has_feature_branch) else {}

        valid: list[dict] = []
        for resolved, entry in raw_valid:
            branch = logs.redact(entry.get('branch') or '')[:120]
            detached = bool(entry.get('detached'))
            commit_subject = self._last_commit_subject(resolved)
            pr_info = prs_by_branch.get(branch) if branch and branch.lower() not in FORBIDDEN_BRANCHES else None
            pr_title = (pr_info.get('titulo') or '') if pr_info else ''
            own_commit_subject = (
                '' if extract_card_numbers(branch, resolved.name, pr_title)
                else self._own_commit_subject(resolved)
            )
            identity = _format_worktree_identity(
                branch=branch,
                detached=detached,
                wt_name=resolved.name,
                pr_info=pr_info,
                commit_subject=commit_subject,
                own_commit_subject=own_commit_subject,
            )
            valid.append({
                'caminho': str(resolved),
                'nome': resolved.name,
                'branch': branch,
                'commit': (entry.get('commit') or '')[:12],
                'detached': detached,
                **identity,
            })

        valid.sort(key=lambda item: item['nome'].casefold())
        return {
            'ok': True,
            'worktrees': valid,
            'pasta_raiz': str(self.allowed_worktrees_root),
        }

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
        commits_branch = self._branch_commits(wt, 'main')
        sugestao = self._suggest_fields(wt, branch, commits_branch, alterados, arquivos_branch)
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
            'sugestao': sugestao,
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

    def _repo_visibility(self, wt: Path) -> bool | None:
        """Consulta somente leitura se o repositório é público (True), privado (False) ou desconhecido (None)."""
        res = self._gh(wt, 'repo', 'view', '--json', 'isPrivate', timeout=8)
        if res.returncode != 0:
            return None
        try:
            data = json.loads(res.stdout)
        except ValueError:
            return None
        if isinstance(data, dict) and isinstance(data.get('isPrivate'), bool):
            return not data['isPrivate']
        return None

    def actions_status(self, worktree: str | None = None) -> dict:
        """Consulta conservadora de minutos do GitHub Actions; retorna indisponível ou explica quando não aplicável."""
        como_obter = (
            'Para consultar em repositórios privados, use o login já autenticado no GitHub CLI (gh) '
            'com acesso à cobrança (Billing) do plano, ou confira em GitHub → Settings → Billing.'
        )
        fallback = {
            'ok': True,
            'disponivel': False,
            'publico': None,
            'nao_aplicavel': False,
            'rotulo': 'Minutos restantes: indisponível',
            'detalhe': 'Depende do acesso à cobrança e do plano da conta. Enquanto o repositório for público, o GitHub Actions é gratuito.',
            'como_obter': como_obter,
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
        if res.returncode == 0:
            try:
                data = json.loads(res.stdout)
            except ValueError:
                data = None
            if isinstance(data, dict):
                included = data.get('included_minutes')
                used = data.get('total_minutes_used')
                if isinstance(included, (int, float)) and isinstance(used, (int, float)) and included > 0:
                    remaining = max(0, int(included - used))
                    return {
                        'ok': True,
                        'disponivel': True,
                        'publico': None,
                        'nao_aplicavel': False,
                        'minutos_restantes': remaining,
                        'minutos_usados': int(used),
                        'minutos_incluidos': int(included),
                        'rotulo': f'Minutos restantes: ~{remaining} de {int(included)}',
                        'detalhe': f'Estimativa da conta {gh_conta} (multiplicadores de runner e ciclo variam por plano).',
                        'como_obter': '',
                        'fonte': f'users/{gh_conta}/settings/billing/actions',
                    }

        is_public = self._repo_visibility(wt)
        if is_public is True:
            return {
                'ok': True,
                'disponivel': False,
                'publico': True,
                'nao_aplicavel': True,
                'rotulo': 'Repositório público: Actions gratuito',
                'detalhe': 'Enquanto o repositório for público, o GitHub Actions padrão é gratuito e não consome minutos pagos.',
                'como_obter': como_obter,
                'fonte': 'gh repo view',
            }
        if is_public is False:
            return {**fallback, 'publico': False}
        return fallback
