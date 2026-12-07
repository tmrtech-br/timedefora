"""Verificação e instalação de um PC para rodar o agente dos consoles (MEL-0097).

Regras: nada é instalado sem o usuário confirmar o plano; só fontes oficiais (winget e o repositório do
projeto); nenhum token aparece em comando, registro ou resposta; o chiaki-ng e o ViGEmBus só entram quando
o usuário marca que este agente usa a rota antiga. Todo acesso ao sistema passa por `Sistema`, para teste.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

REPO_URL = 'https://github.com/tmrtech-br/timedefora.git'
ORIGIN_RE = re.compile(r'github\.com[/:]tmrtech-br/timedefora(?:\.git)?/?$', re.I)
PY_VERSIONS = ('3.11', '3.12', '3.13')
PY_WINGET = 'Python.Python.3.11'
TASK_NAME = 'Time de Fora - Agente'
OLD_TASK_NAME = 'Time de Fora - Iniciar'
FIREWALL_NAME = 'Time de Fora - Agente (Python)'
MIN_DISK_GB = 5.0
WIN11_BUILD = 22000
TOKEN_RE = re.compile(r'^[A-Za-z0-9_\-.=+/]{16,200}$')
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
WINGET_FLAGS = ['--exact', '--silent', '--accept-package-agreements', '--accept-source-agreements']
# 0 = instalado; 0x8A150061 / 0x8A15002B = já instalado ou sem atualização aplicável
WINGET_OK = {0, 0x8A150061, 0x8A15002B}


class Sistema:
    """Tudo que toca o Windows. Os testes trocam esta classe por uma de mentira."""

    def run(self, args, timeout=60, cwd=None, env=None):
        try:
            p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, cwd=cwd, env=env,
                               encoding='utf-8', errors='replace', creationflags=NO_WINDOW)
            return p.returncode, (p.stdout or '') + (p.stderr or '')
        except FileNotFoundError:
            return 127, 'não encontrado'
        except subprocess.TimeoutExpired:
            return 124, 'tempo esgotado'
        except OSError as e:
            return 126, e.__class__.__name__

    def stream(self, args, on_line, timeout=1800, cwd=None, env=None):
        try:
            p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=cwd, env=env,
                                 encoding='utf-8', errors='replace', creationflags=NO_WINDOW)
        except OSError as e:
            on_line(f'Não foi possível iniciar: {e.__class__.__name__}')
            return 126
        timer = threading.Timer(timeout, p.kill)
        timer.start()
        try:
            for line in p.stdout:
                line = line.rstrip()
                if line:
                    on_line(line)
            return p.wait()
        finally:
            timer.cancel()

    def ps(self, script, timeout=60, env=None):
        merged = {**os.environ, **(env or {})}
        return self.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', script],
                        timeout=timeout, env=merged)

    def exists(self, path) -> bool:
        return Path(path).exists()

    def read_text(self, path) -> str:
        return Path(path).read_text(encoding='utf-8-sig')

    def write_text(self, path, text: str) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + '.tmp')
        tmp.write_text(text, encoding='utf-8')
        os.replace(tmp, target)

    def copy(self, src, dst) -> None:
        shutil.copyfile(src, dst)

    def disk_free_gb(self, path) -> float:
        p = Path(path)
        while not p.exists() and p.parent != p:
            p = p.parent
        return shutil.disk_usage(p).free / 1073741824

    def windows_build(self) -> int:
        return sys.getwindowsversion().build if hasattr(sys, 'getwindowsversion') else 0

    def hostname(self) -> str:
        return platform.node()

    def http(self, url, *, method='GET', headers=None, body=None, timeout=6):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            **({'Content-Type': 'application/json'} if data is not None else {}), **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (url validada por quem chama)
                return r.status, r.read(65536).decode('utf-8', 'replace')
        except urllib.error.HTTPError as e:
            return e.code, ''
        except (urllib.error.URLError, OSError, ValueError) as e:
            return 0, e.__class__.__name__


@dataclass
class Ctx:
    repo: Path
    home: Path
    s: Sistema = field(default_factory=Sistema)
    usa_chiaki: bool = False

    @property
    def agent_dir(self) -> Path:
        return self.repo / 'agent'

    @property
    def venv_python(self) -> Path:
        return self.home / 'agent-venv' / 'Scripts' / 'python.exe'

    @property
    def venv_pythonw(self) -> Path:
        return self.home / 'agent-venv' / 'Scripts' / 'pythonw.exe'

    @property
    def config(self) -> Path:
        return self.agent_dir / 'config.json'


def default_ctx() -> Ctx:
    home = Path(os.environ.get('PAINEL_HOME') or (Path(os.environ.get('LOCALAPPDATA', '.')) / 'Timedefora'))
    return Ctx(repo=Path(__file__).resolve().parents[2], home=home)


# ---- verificações ----------------------------------------------------------------------------------------------
def _r(id_, grupo, titulo, estado, detalhe, correcao=None, manual=None):
    """estado: ok | falta | atencao | info. `correcao` = id do passo que resolve; `manual` = o que o usuário faz."""
    return {'id': id_, 'grupo': grupo, 'titulo': titulo, 'estado': estado, 'detalhe': detalhe, 'correcao': correcao, 'manual': manual}


def _python_info(s: Sistema, exe: str, extra=()):
    rc, out = s.run([exe, *extra, '-c', 'import sys;print(sys.executable);print("%d.%d"%sys.version_info[:2])'], timeout=15)
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    if rc == 0 and len(lines) >= 2:
        return lines[-2], lines[-1]
    return None


def find_python(ctx: Ctx, memo: dict | None = None):
    """(caminho, versão) de um Python 3.11–3.13 do sistema, ou None. Acha também o recém-instalado pelo winget."""
    if memo is not None and 'python' in memo:
        return memo['python']
    local = Path(os.environ.get('LOCALAPPDATA', '.')) / 'Programs' / 'Python'
    candidates = [('py', (f'-{v}',)) for v in PY_VERSIONS]
    candidates += [(str(local / f'Python{v.replace(".", "")}' / 'python.exe'), ()) for v in PY_VERSIONS]
    candidates.append(('python', ()))
    found = None
    for exe, extra in candidates:
        info = _python_info(ctx.s, exe, extra)
        if info and info[1] in PY_VERSIONS and 'WindowsApps' not in info[0]:
            found = info
            break
    if memo is not None:
        memo['python'] = found
    return found


def _config(ctx: Ctx, memo: dict):
    if 'config' not in memo:
        try:
            data = json.loads(ctx.s.read_text(ctx.config))
            memo['config'] = (data if isinstance(data, dict) else None, None if isinstance(data, dict) else 'formato inválido')
        except FileNotFoundError:
            memo['config'] = (None, 'ausente')
        except (OSError, ValueError):
            memo['config'] = (None, 'ilegível')
    return memo['config']


CHIAKI_ONLY = ('vgamepad',)  # só a rota chiaki-ng usa; instalar abriria o instalador do driver ViGEmBus


def requirements_path(ctx: Ctx) -> Path:
    """requirements.txt do agente; sem a rota chiaki-ng, uma cópia sem os pacotes que só ela usa."""
    original = ctx.agent_dir / 'requirements.txt'
    if ctx.usa_chiaki:
        return original
    lines = [ln for ln in ctx.s.read_text(original).splitlines()
             if not ln.strip().lower().startswith(CHIAKI_ONLY)]
    target = ctx.home / 'requirements-agente.txt'
    ctx.s.write_text(target, '\n'.join(lines) + '\n')
    return target


def _venv_run(ctx: Ctx, code: str, timeout=60):
    return ctx.s.run([str(ctx.venv_python), '-c', code], timeout=timeout, cwd=str(ctx.agent_dir))


def c_windows(ctx, memo):
    build = ctx.s.windows_build()
    if build >= WIN11_BUILD:
        return _r('windows', 'Sistema', 'Windows 11', 'ok', f'Windows 11 (compilação {build}).')
    return _r('windows', 'Sistema', 'Windows 11', 'falta',
              f'Este PC não é Windows 11 (compilação {build or "desconhecida"}). O agente foi validado no Windows 11.',
              manual='Atualize para o Windows 11 antes de seguir.')


def c_disco(ctx, memo):
    free = ctx.s.disk_free_gb(ctx.home)
    if free >= MIN_DISK_GB:
        return _r('disco', 'Sistema', 'Espaço em disco', 'ok', f'{free:.0f} GB livres.')
    return _r('disco', 'Sistema', 'Espaço em disco', 'falta', f'Só {free:.1f} GB livres; são necessários {MIN_DISK_GB:.0f} GB.',
              manual='Libere espaço no disco do usuário.')


def c_winget(ctx, memo):
    rc, out = ctx.s.run(['winget', '--version'], timeout=20)
    memo['winget'] = rc == 0
    if rc == 0:
        return _r('winget', 'Programas', 'winget (instalador do Windows)', 'ok', f'Versão {out.strip()}.')
    return _r('winget', 'Programas', 'winget (instalador do Windows)', 'falta', 'winget não encontrado.',
              manual='Abra a Microsoft Store, atualize o "Instalador de Aplicativo" e tente de novo.')


def c_git(ctx, memo):
    rc, out = ctx.s.run(['git', '--version'], timeout=15)
    memo['git'] = rc == 0
    if rc == 0:
        return _r('git', 'Programas', 'Git', 'ok', out.strip())
    return _r('git', 'Programas', 'Git', 'falta', 'Git não encontrado.', correcao='instalar_git')


def c_python(ctx, memo):
    info = find_python(ctx, memo)
    if info:
        return _r('python', 'Programas', 'Python 3.11 a 3.13', 'ok', f'Python {info[1]} encontrado.')
    return _r('python', 'Programas', 'Python 3.11 a 3.13', 'falta', 'Nenhum Python 3.11 a 3.13 encontrado (o de produção é o 3.11).',
              correcao='instalar_python')


def c_repo(ctx, memo):
    repo = ctx.repo
    if not ctx.s.exists(repo / '.git'):
        return _r('repo', 'Repositório', 'Repositório do projeto', 'falta', f'{repo} não é um clone do projeto.',
                  manual=f'Clone com: git clone {REPO_URL}')
    rc, origin = ctx.s.run(['git', '-C', str(repo), 'remote', 'get-url', 'origin'], timeout=15)
    if rc != 0 or not ORIGIN_RE.search(origin.strip()):
        return _r('repo', 'Repositório', 'Repositório do projeto', 'atencao', 'A origem do clone não é o repositório do projeto.',
                  manual=f'Confira com "git remote -v". O esperado é {REPO_URL}')
    rc, status = ctx.s.run(['git', '-C', str(repo), 'status', '--porcelain', '--untracked-files=no'], timeout=20)
    dirty = bool(status.strip())
    ctx.s.run(['git', '-C', str(repo), 'fetch', '--quiet', 'origin', 'main'], timeout=45)
    rc, counts = ctx.s.run(['git', '-C', str(repo), 'rev-list', '--left-right', '--count', 'HEAD...origin/main'], timeout=15)
    parts = counts.split()
    ahead, behind = (int(parts[0]), int(parts[1])) if rc == 0 and len(parts) == 2 and all(p.isdigit() for p in parts) else (0, 0)
    where = 'Pasta recomendada para um PC novo: C:\\TimeDeFora\\locaplay. ' if str(repo).lower() != r'c:\timedefora\locaplay' else ''
    if behind and not dirty and not ahead:
        return _r('repo', 'Repositório', 'Repositório do projeto', 'atencao', f'{behind} atualização(ões) disponível(is). {where}', correcao='atualizar_repo')
    if behind:
        return _r('repo', 'Repositório', 'Repositório do projeto', 'atencao',
                  f'Desatualizado ({behind} atrás) mas há alterações locais; não atualizo sozinho.',
                  manual='Resolva as alterações locais e rode "git pull --ff-only".')
    return _r('repo', 'Repositório', 'Repositório do projeto', 'ok', f'Atualizado. {where}'.strip())


def c_venv(ctx, memo):
    if ctx.s.exists(ctx.venv_python):
        rc, out = ctx.s.run([str(ctx.venv_python), '--version'], timeout=15)
        memo['venv'] = rc == 0
        if rc == 0:
            return _r('venv', 'Programas', 'Ambiente Python do agente', 'ok', f'{out.strip()} em {ctx.venv_python.parent.parent}.')
    memo['venv'] = False
    return _r('venv', 'Programas', 'Ambiente Python do agente', 'falta', f'Falta {ctx.venv_python.parent.parent}.', correcao='criar_venv')


def c_pacotes(ctx, memo):
    if not memo.get('venv'):
        return _r('pacotes', 'Bibliotecas', 'Bibliotecas do agente', 'falta', 'Depende do ambiente Python.', correcao='instalar_pacotes')
    try:
        req = requirements_path(ctx)
    except OSError:
        return _r('pacotes', 'Bibliotecas', 'Bibliotecas do agente', 'falta', 'Não foi possível ler requirements.txt.')
    rc, out = ctx.s.run([str(ctx.venv_python), '-m', 'pip', 'install', '--dry-run', '--disable-pip-version-check', '--no-input',
                         '-r', str(req)], timeout=120, cwd=str(ctx.agent_dir))
    would = re.search(r'Would install (.+)', out)
    if rc == 0 and not would:
        memo['pacotes'] = True
        return _r('pacotes', 'Bibliotecas', 'Bibliotecas do agente', 'ok', 'Todas as bibliotecas de requirements.txt estão instaladas (aiortc fixo em 1.17.0).')
    memo['pacotes'] = False
    if would:
        names = [re.sub(r'-\d.*$', '', x) for x in would.group(1).split()]
        return _r('pacotes', 'Bibliotecas', 'Bibliotecas do agente', 'falta', f'Faltam ou estão fora da versão: {", ".join(names[:12])}.', correcao='instalar_pacotes')
    return _r('pacotes', 'Bibliotecas', 'Bibliotecas do agente', 'falta', 'Não foi possível conferir as bibliotecas.', correcao='instalar_pacotes')


def c_video(ctx, memo):
    if not memo.get('pacotes'):
        return _r('video', 'Bibliotecas', 'Codificador de vídeo (PyAV/libx264)', 'falta', 'Depende das bibliotecas.', correcao='instalar_pacotes')
    rc, out = _venv_run(ctx, "import av;av.codec.Codec('libx264','w');print('ok')")
    if rc == 0 and 'ok' in out:
        return _r('video', 'Bibliotecas', 'Codificador de vídeo (PyAV/libx264)', 'ok', 'libx264 disponível.')
    return _r('video', 'Bibliotecas', 'Codificador de vídeo (PyAV/libx264)', 'falta', 'PyAV sem libx264.', correcao='instalar_pacotes')


def c_ocr(ctx, memo):
    if not memo.get('pacotes'):
        return _r('ocr', 'Bibliotecas', 'Leitura de tela do Windows (OCR)', 'falta', 'Depende das bibliotecas.', correcao='instalar_pacotes')
    code = ("from winrt.windows.media.ocr import OcrEngine;"
            "print('ok' if OcrEngine.try_create_from_user_profile_languages() is not None else 'semidioma')")
    rc, out = _venv_run(ctx, code)
    if rc == 0 and 'ok' in out and 'semidioma' not in out:
        return _r('ocr', 'Bibliotecas', 'Leitura de tela do Windows (OCR)', 'ok', 'OCR do Windows disponível.')
    if 'semidioma' in out:
        return _r('ocr', 'Bibliotecas', 'Leitura de tela do Windows (OCR)', 'atencao', 'O Windows não tem pacote de idioma com OCR.',
                  manual='Configurações → Hora e idioma → Idioma e região → adicione o pacote de idioma (Português e Inglês).')
    return _r('ocr', 'Bibliotecas', 'Leitura de tela do Windows (OCR)', 'falta', 'Biblioteca winrt de OCR indisponível.', correcao='instalar_pacotes')


def c_chiaki(ctx, memo):
    if not ctx.usa_chiaki:
        return _r('chiaki', 'Opcional', 'chiaki-ng e ViGEmBus', 'info', 'Não usados: o agente fala direto com o console. Só marque se este agente usar a rota antiga.')
    path = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'chiaki-ng' / 'chiaki.exe'
    rc, out = ctx.s.ps("(Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object { $_.FriendlyName -like '*Virtual Gamepad Emulation Bus*' } | Measure-Object).Count")
    vigem = rc == 0 and out.strip().isdigit() and int(out.strip()) > 0
    faltam = [n for n, ok in (('chiaki-ng', ctx.s.exists(path)), ('driver ViGEmBus', vigem)) if not ok]
    if not faltam:
        return _r('chiaki', 'Opcional', 'chiaki-ng e ViGEmBus', 'ok', 'chiaki-ng e ViGEmBus instalados.')
    return _r('chiaki', 'Opcional', 'chiaki-ng e ViGEmBus', 'falta', f'Faltam: {", ".join(faltam)}.',
              manual='Instale pelos instaladores oficiais: github.com/streetpea/chiaki-ng e github.com/nefarius/ViGEmBus (como administrador; reinicie o PC).')


def c_config(ctx, memo):
    data, err = _config(ctx, memo)
    if data is None:
        if err == 'ausente':
            return _r('config', 'Configuração', 'config.json do agente', 'falta', 'config.json não existe.', correcao='criar_config')
        return _r('config', 'Configuração', 'config.json do agente', 'falta', f'config.json {err}.', manual='Corrija ou apague o arquivo e rode a verificação de novo.')
    missing = [k for k in ('api_url', 'agent_token', 'api_to_agent_token')
               if not str(data.get(k) or '').strip() or str(data.get(k)).startswith('COLE_')]
    if missing:
        return _r('config', 'Configuração', 'config.json do agente', 'falta', f'Faltam: {", ".join(missing)}.',
                  manual='Use "Informar tokens" abaixo (os tokens aparecem uma vez só no admin do site).')
    url = str(data['api_url'])
    if urllib.parse.urlparse(url).hostname in ('127.0.0.1', 'localhost'):
        return _r('config', 'Configuração', 'config.json do agente', 'atencao',
                  'api_url aponta para este próprio PC. Em um PC só de agente use o endereço HTTPS da API.',
                  manual='Informe api_url com https://api... em "Informar tokens".')
    return _r('config', 'Configuração', 'config.json do agente', 'ok', 'Endereço da API e tokens preenchidos.')


def c_tarefa(ctx, memo):
    for name in (TASK_NAME, OLD_TASK_NAME):
        rc, out = ctx.s.ps(f"if (Get-ScheduledTask -TaskName '{name}' -ErrorAction SilentlyContinue) {{ 'sim' }} else {{ 'nao' }}", timeout=20)
        if rc == 0 and out.strip().endswith('sim'):
            return _r('tarefa', 'Início automático', 'Iniciar o agente com o Windows', 'ok', f'Tarefa "{name}" existe.')
    return _r('tarefa', 'Início automático', 'Iniciar o agente com o Windows', 'falta', 'Não há tarefa de início automático.', correcao='criar_tarefa')


def c_firewall(ctx, memo):
    rc, out = ctx.s.ps(f"if (Get-NetFirewallRule -DisplayName '{FIREWALL_NAME}' -ErrorAction SilentlyContinue) {{ 'sim' }} else {{ 'nao' }}", timeout=20)
    if rc == 0 and out.strip().endswith('sim'):
        return _r('firewall', 'Rede', 'Firewall do Windows para o agente', 'ok', 'Regra para o Python em rede privada existe.')
    return _r('firewall', 'Rede', 'Firewall do Windows para o agente', 'atencao',
              'Sem regra própria. O Windows pergunta na primeira execução; a regra evita a pergunta (pede senha de administrador).',
              correcao='regra_firewall')


def c_api(ctx, memo):
    data, _ = _config(ctx, memo)
    url = str((data or {}).get('api_url') or '').rstrip('/')
    if not url or url.startswith('COLE_'):
        return _r('api', 'Rede', 'API acessível', 'info', 'Informe api_url primeiro.')
    if not _url_ok(url):
        return _r('api', 'Rede', 'API acessível', 'atencao', 'api_url inválida.')
    status, text = ctx.s.http(url + '/health', timeout=6)
    if status == 200:
        return _r('api', 'Rede', 'API acessível', 'ok', 'A API respondeu.')
    return _r('api', 'Rede', 'API acessível', 'atencao', f'A API não respondeu ({status or text}).', manual='Confira internet e api_url.')


def c_agente(ctx, memo):
    status, _ = ctx.s.http('http://127.0.0.1:8765/', timeout=3)
    if status == 200:
        return _r('agente', 'Agente', 'Agente em execução', 'ok', 'O agente responde neste PC.')
    return _r('agente', 'Agente', 'Agente em execução', 'info', 'O agente não está rodando neste PC (esperado antes de terminar a instalação).')


def c_consoles(ctx, memo):
    data, _ = _config(ctx, memo)
    consoles = (data or {}).get('consoles')
    if not isinstance(consoles, dict) or not consoles:
        return _r('consoles', 'Consoles', 'Consoles deste PC', 'info', 'Nenhum console configurado ainda.',
                  manual='Depois do agente online, vincule o console a este agente no admin do site e faça o pareamento pelo painel de testes (login PSN e PIN são manuais).')
    names = sorted(str(k) for k in consoles)[:8]
    return _r('consoles', 'Consoles', 'Consoles deste PC', 'info', f'{len(consoles)} configurado(s): {", ".join(names)}. O pareamento PSN é sempre manual.')


CHECKS = (c_windows, c_disco, c_winget, c_git, c_python, c_repo, c_venv, c_pacotes, c_video, c_ocr, c_chiaki,
          c_config, c_tarefa, c_firewall, c_api, c_agente, c_consoles)


def verificar(ctx: Ctx) -> list[dict]:
    memo: dict = {}
    out = []
    for fn in CHECKS:
        try:
            out.append(fn(ctx, memo))
        except Exception as e:  # uma checagem quebrada não derruba a tela
            out.append(_r(fn.__name__[2:], 'Sistema', fn.__name__[2:], 'atencao', f'Não foi possível verificar ({e.__class__.__name__}).'))
    return out


# ---- passos de instalação ---------------------------------------------------------------------------------------
class StepError(Exception):
    pass


def _winget(ctx: Ctx, log, package):
    rc = ctx.s.stream(['winget', 'install', '--id', package, *WINGET_FLAGS], log)
    if (rc & 0xFFFFFFFF) not in WINGET_OK:
        raise StepError(f'winget terminou com código {rc}.')


def s_instalar_git(ctx, log):
    _winget(ctx, log, 'Git.Git')


def s_instalar_python(ctx, log):
    _winget(ctx, log, PY_WINGET)


def s_atualizar_repo(ctx, log):
    rc, status = ctx.s.run(['git', '-C', str(ctx.repo), 'status', '--porcelain', '--untracked-files=no'], timeout=20)
    if status.strip():
        raise StepError('Há alterações locais no repositório; não atualizo sozinho.')
    if ctx.s.stream(['git', '-C', str(ctx.repo), 'pull', '--ff-only', 'origin', 'main'], log, timeout=300) != 0:
        raise StepError('git pull falhou.')


def s_criar_venv(ctx, log):
    info = find_python(ctx)
    if not info:
        raise StepError('Python 3.11 a 3.13 não encontrado. Instale o Python e rode de novo.')
    ctx.venv_python.parent.parent.parent.mkdir(parents=True, exist_ok=True)
    if ctx.s.stream([info[0], '-m', 'venv', str(ctx.venv_python.parent.parent)], log, timeout=300) != 0:
        raise StepError('Não foi possível criar o ambiente Python.')


def s_instalar_pacotes(ctx, log):
    if not ctx.s.exists(ctx.venv_python):
        raise StepError('O ambiente Python não existe.')
    rc = ctx.s.stream([str(ctx.venv_python), '-m', 'pip', 'install', '--disable-pip-version-check', '--no-input',
                       '-r', str(requirements_path(ctx))], log, timeout=1800, cwd=str(ctx.agent_dir))
    if rc != 0:
        raise StepError('pip install falhou (veja as últimas linhas).')


def s_criar_config(ctx, log):
    if ctx.s.exists(ctx.config):
        log('config.json já existe; mantido.')
        return
    ctx.s.copy(ctx.agent_dir / 'config.example.json', ctx.config)
    log('config.json criado a partir do exemplo (sem tokens).')


def s_criar_tarefa(ctx, log):
    script = (
        "$a=New-ScheduledTaskAction -Execute $env:TDF_PYW -Argument '-m consoleagent --config .\\config.json' -WorkingDirectory $env:TDF_AGENT;"
        "$t=New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME;"
        "$st=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable "
        "-ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1);"
        f"Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $a -Trigger $t -Settings $st -Force | Out-Null")
    pyw = ctx.venv_pythonw if ctx.s.exists(ctx.venv_pythonw) else ctx.venv_python
    rc, out = ctx.s.ps(script, timeout=60, env={'TDF_PYW': str(pyw), 'TDF_AGENT': str(ctx.agent_dir)})
    if rc != 0:
        raise StepError('Não foi possível criar a tarefa de início automático.')
    log(f'Tarefa "{TASK_NAME}" criada: inicia o agente ao entrar no Windows.')


def s_regra_firewall(ctx, log):
    exe = str(ctx.venv_python).replace("'", "''")
    inner = (f"New-NetFirewallRule -DisplayName '{FIREWALL_NAME}' -Direction Inbound -Action Allow -Profile Private "
             f"-Program '{exe}' | Out-Null").replace("'", "''")
    log('O Windows vai pedir permissão de administrador (UAC). Aceite para criar a regra.')
    ctx.s.ps(f"Start-Process powershell.exe -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList '-NoProfile','-Command','{inner}'", timeout=180)
    rc, out = ctx.s.ps(f"if (Get-NetFirewallRule -DisplayName '{FIREWALL_NAME}' -ErrorAction SilentlyContinue) {{ 'sim' }} else {{ 'nao' }}", timeout=20)
    if not out.strip().endswith('sim'):
        raise StepError('A regra não foi criada (permissão de administrador recusada?). Pode continuar sem ela.')


def s_iniciar_agente(ctx, log):
    from . import services
    result = services.run_action('agente', 'iniciar')
    log(str(result.get('mensagem') or result.get('erro') or ''))
    if not result.get('ok'):
        raise StepError('O agente não iniciou.')


STEPS = {
    'instalar_git': ('Instalar o Git', 'winget install --id Git.Git --exact --silent', s_instalar_git),
    'instalar_python': ('Instalar o Python 3.11', f'winget install --id {PY_WINGET} --exact --silent', s_instalar_python),
    'atualizar_repo': ('Atualizar o repositório', 'git pull --ff-only origin main', s_atualizar_repo),
    'criar_venv': ('Criar o ambiente Python do agente', 'python -m venv <pasta Timedefora>\\agent-venv', s_criar_venv),
    'instalar_pacotes': ('Instalar as bibliotecas do agente', 'pip install -r requirements.txt (sem vgamepad, que só a rota chiaki-ng usa)', s_instalar_pacotes),
    'criar_config': ('Criar o config.json (sem tokens)', 'copiar config.example.json para config.json', s_criar_config),
    'criar_tarefa': ('Iniciar o agente com o Windows', f'tarefa agendada "{TASK_NAME}" (ao entrar no Windows, sem administrador)', s_criar_tarefa),
    'regra_firewall': ('Regra de firewall para o agente', f'regra "{FIREWALL_NAME}" (rede privada; pede administrador)', s_regra_firewall),
    'iniciar_agente': ('Iniciar o agente', 'iniciar o agente sem janela', s_iniciar_agente),
}
ORDER = tuple(STEPS)
ADMIN_STEPS = {'regra_firewall'}


def plano(resultados: list[dict]) -> list[dict]:
    """Passos necessários, na ordem certa, só dos que resolvem alguma pendência. Iniciar o agente fecha a lista
    quando as bibliotecas e o config estão (ou ficarão) prontos."""
    needed = {r['correcao'] for r in resultados if r.get('correcao') and r['estado'] in ('falta', 'atencao')}
    by_id = {r['id']: r for r in resultados}
    tokens_ok = by_id.get('config', {}).get('estado') == 'ok'
    agente_roda = by_id.get('agente', {}).get('estado') == 'ok'
    if tokens_ok and not agente_roda:
        needed.add('iniciar_agente')
    return [{'id': i, 'titulo': STEPS[i][0], 'comando': STEPS[i][1], 'admin': i in ADMIN_STEPS} for i in ORDER if i in needed]


# ---- execução em segundo plano -----------------------------------------------------------------------------------
def redact(text: str) -> str:
    from . import logs
    return logs.redact(text)[:300]


class Job:
    """Uma instalação por vez; o painel consulta o andamento."""
    def __init__(self):
        self.lock = threading.Lock()
        self.state = {'rodando': False, 'ok': None, 'passos': [], 'linhas': [], 'inicio': None, 'fim': None}
        self._lines: deque = deque(maxlen=300)

    def snapshot(self) -> dict:
        with self.lock:
            return {**self.state, 'passos': [dict(p) for p in self.state['passos']], 'linhas': list(self._lines)}

    def start(self, ctx: Ctx, ids: list[str]) -> tuple[bool, str]:
        with self.lock:
            if self.state['rodando']:
                return False, 'Já existe uma instalação em andamento.'
            self._lines.clear()
            self.state.update(rodando=True, ok=None, inicio=time.time(), fim=None,
                              passos=[{'id': i, 'titulo': STEPS[i][0], 'estado': 'espera'} for i in ids])
        threading.Thread(target=self._run, args=(ctx, ids), daemon=True, name='painel-instalacao').start()
        return True, 'Instalação iniciada.'

    def _log(self, text: str):
        with self.lock:
            self._lines.append(redact(text))

    def _set(self, index: int, estado: str):
        with self.lock:
            self.state['passos'][index]['estado'] = estado

    def _run(self, ctx: Ctx, ids: list[str]):
        ok = True
        for n, step_id in enumerate(ids):
            if not ok:
                self._set(n, 'pulado')
                continue
            self._set(n, 'rodando')
            self._log(f'== {STEPS[step_id][0]}')
            try:
                STEPS[step_id][2](ctx, self._log)
                self._set(n, 'ok')
            except StepError as e:
                self._log(f'Falhou: {e}')
                self._set(n, 'falhou')
                ok = step_id == 'regra_firewall'  # o firewall é opcional: o Windows ainda pergunta sozinho
                if step_id == 'regra_firewall':
                    self._set(n, 'atencao')
            except Exception as e:
                self._log(f'Erro inesperado: {e.__class__.__name__}')
                self._set(n, 'falhou')
                ok = False
        with self.lock:
            self.state.update(rodando=False, ok=ok, fim=time.time())


JOB = Job()


def validar_ids(ids) -> list[str] | None:
    if not isinstance(ids, list) or not ids or len(ids) > len(STEPS):
        return None
    clean = [i for i in ids if isinstance(i, str) and i in STEPS]
    if len(clean) != len(ids) or len(set(clean)) != len(clean):
        return None
    return [i for i in ORDER if i in clean]


# ---- tokens --------------------------------------------------------------------------------------------------------
def _url_ok(url: str) -> bool:
    p = urllib.parse.urlparse(url)
    if p.scheme == 'https' and p.hostname:
        return True
    return p.scheme == 'http' and p.hostname in ('127.0.0.1', 'localhost')


def salvar_tokens(ctx: Ctx, api_url: str, agent_token: str, api_to_agent_token: str) -> dict:
    """Valida o token do agente na API (heartbeat) e só então grava no config.json. Nunca devolve os tokens."""
    api_url = (api_url or '').strip().rstrip('/')
    agent_token, api_to_agent_token = (agent_token or '').strip(), (api_to_agent_token or '').strip()
    if not _url_ok(api_url):
        return {'ok': False, 'mensagem': 'api_url deve começar com https:// (ou http://127.0.0.1 neste mesmo PC).'}
    if not TOKEN_RE.match(agent_token) or not TOKEN_RE.match(api_to_agent_token):
        return {'ok': False, 'mensagem': 'Os tokens parecem incompletos. Copie de novo, inteiros e sem espaços.'}
    if agent_token == api_to_agent_token:
        return {'ok': False, 'mensagem': 'Os dois tokens são diferentes. Confira se não colou o mesmo nos dois campos.'}
    status, _ = ctx.s.http(api_url + '/agents/heartbeat', method='POST', body={'consoles': []},
                           headers={'Authorization': f'Bearer {agent_token}'}, timeout=10)
    if status == 401:
        return {'ok': False, 'mensagem': 'A API recusou o token do agente. Confira se é o token "agente → API" do admin.'}
    if status != 200:
        return {'ok': False, 'mensagem': 'Não foi possível falar com a API neste endereço. Confira a internet e o api_url.'}
    try:
        if ctx.s.exists(ctx.config):
            data = json.loads(ctx.s.read_text(ctx.config))
            ctx.s.copy(ctx.config, ctx.config.with_name(f'config.json.bak-{time.strftime("%Y%m%d-%H%M%S")}'))
        else:
            data = json.loads(ctx.s.read_text(ctx.agent_dir / 'config.example.json'))
        if not isinstance(data, dict):
            return {'ok': False, 'mensagem': 'config.json existente tem formato inválido.'}
        data.update(api_url=api_url, agent_token=agent_token, api_to_agent_token=api_to_agent_token)
        ctx.s.write_text(ctx.config, json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    except (OSError, ValueError):
        return {'ok': False, 'mensagem': 'Não foi possível gravar o config.json.'}
    return {'ok': True, 'mensagem': 'Token do agente aceito pela API e config.json gravado. O token "API → agente" não pode ser testado daqui.'}


# ---- este PC e agentes ---------------------------------------------------------------------------------------------
def pc_info(ctx: Ctx) -> dict:
    return {'nome': ctx.s.hostname(), 'windows_compilacao': ctx.s.windows_build(), 'repositorio': str(ctx.repo), 'dados': str(ctx.home)}


def agentes(ctx: Ctx) -> dict:
    """Agentes cadastrados e em qual PC cada um roda (nome do PC informado no cadastro do agente)."""
    data, err = _config(ctx, {})
    if not data or str(data.get('agent_token') or '').startswith('COLE_') or not str(data.get('agent_token') or '').strip():
        return {'ok': False, 'mensagem': 'Informe os tokens do agente para listar os agentes.', 'pc': pc_info(ctx)}
    url = str(data.get('api_url') or '').rstrip('/')
    if not _url_ok(url):
        return {'ok': False, 'mensagem': 'api_url inválida no config.json.', 'pc': pc_info(ctx)}
    status, text = ctx.s.http(url + '/agents/fleet', headers={'Authorization': f'Bearer {data["agent_token"]}'}, timeout=8)
    pc = pc_info(ctx)
    if status == 404:
        return {'ok': False, 'mensagem': 'A API ainda não tem a lista de agentes (atualize a API).', 'pc': pc}
    if status != 200:
        return {'ok': False, 'mensagem': 'Não foi possível consultar a API.', 'pc': pc}
    try:
        payload = json.loads(text)
        items = payload.get('agents') if isinstance(payload, dict) else None
        if not isinstance(items, list):
            raise ValueError
    except ValueError:
        return {'ok': False, 'mensagem': 'Resposta inesperada da API.', 'pc': pc}
    mine = pc['nome'].lower()
    out = []
    for a in items[:100]:
        if not isinstance(a, dict):
            continue
        host = str(a.get('host_name') or '')
        out.append({'nome': str(a.get('name') or ''), 'pc': host, 'versao': str(a.get('agent_version') or ''),
                    'estado': str(a.get('status') or ''), 'ultimo_sinal': a.get('last_heartbeat_at'),
                    'consoles': a.get('consoles'), 'consoles_online': a.get('consoles_online'), 'capacidade': a.get('max_simultaneous_consoles'),
                    'este_pc': bool(a.get('self')), 'nome_pc_diferente': bool(a.get('self') and host and host.lower() != mine)})
    return {'ok': True, 'agentes': out, 'pc': pc}
