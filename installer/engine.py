"""Etapas explícitas; falhas interrompem dependentes e podem ser repetidas."""
from dataclasses import dataclass, field
from pathlib import Path
import json
import os
import shutil
import subprocess
import time
import urllib.request

from installer import psn
from installer.files import BackupError, inventory, reject_links, remap_tree, verify_manifest, write_manifest
from installer.vault import VaultError, protect_secret, read_secret, seal, unseal

REPO = 'https://github.com/tmrtech-br/timedefora.git'
MANUAL = ('Refazer logins: GitHub CLI, Orca, Claude, Codex e Gemini.\n'
          'Reconectar integrações e conferir túnel/DNS.\n'
          'Instalar drivers de GPU, captura e controle; conferir ViGEmBus, chiaki-ng e PS Remote Play.\n'
          'Refazer o login Sony das contas PSN que o painel pedir.\n'
          'Validar consoles e acesso externo com o responsável.\n'
          'Guardar duas cópias do backup e a senha fora do computador.')


class StageError(RuntimeError):
    pass


def command(args, accepted=(0,), timeout=3600):
    """Saída externa pode conter credenciais. Nunca encaminhar para UI ou logs."""
    try:
        result = subprocess.run([str(a) for a in args], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        raise StageError('Comando indisponível ou tempo esgotado. Confira as ferramentas instaladas.') from None
    if result.returncode not in accepted:
        raise StageError(f'Comando falhou (código {result.returncode}). Corrija a etapa e tente novamente.')


def ps(script, *args):
    command(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script, *args])


def copy_tree(source, target, excluded=(), files=(), preserve_newer=False):
    if not source.exists():
        return
    inventory(source)  # nunca seguir junctions, mesmo fora dos caminhos copiados
    reject_links(target)
    if target.exists():
        inventory(target)
    target.mkdir(parents=True, exist_ok=True)
    args = ['robocopy', source, target, '/E', '/COPY:DAT', '/DCOPY:DAT', '/R:1', '/W:1', '/XJ',
            '/NFL', '/NDL', '/NJH', '/NJS', '/NP']
    if preserve_newer:
        args.append('/XO')
    if excluded:
        args += ['/XD', *excluded]
    if files:
        args += ['/XF', *files]
    command(args, tuple(range(8)))


def restore_file(source, target):
    reject_links(source)
    reject_links(target)
    if not target.exists() or source.stat().st_mtime_ns >= target.stat().st_mtime_ns:
        shutil.copy2(source, target)


def no_orca():
    ps("if (Get-Process -Name 'Orca*' -ErrorAction SilentlyContinue) { exit 9 }")


@dataclass
class Settings:
    backup: Path
    root: Path
    password: str = field(repr=False)
    mode: str = 'restore'
    user: Path = field(default_factory=lambda: Path(os.environ['USERPROFILE']))
    local: Path = field(default_factory=lambda: Path(os.environ['LOCALAPPDATA']))
    roaming: Path = field(default_factory=lambda: Path(os.environ['APPDATA']))
    warnings: list = field(default_factory=list)   # avisos sem segredos, mostrados no resumo

    @property
    def tdf(self):
        return self.local / 'Timedefora'

    @property
    def repo(self):
        return self.root / 'locaplay'


def program(relative):
    return any(Path(os.environ[name], relative).is_file()
               for name in ('ProgramFiles', 'ProgramFiles(x86)') if os.environ.get(name))


def vigembus():
    import winreg
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Services\ViGEmBus'))
    except OSError:
        return False
    return True


REMOTE_PLAY_TOOLS = (('StreetPea.chiaki-ng', lambda: program('chiaki-ng/chiaki.exe')),
                     ('PlayStation.PSRemotePlay', lambda: program('Sony/PS Remote Play/RemotePlay.exe')),
                     ('ViGEm.ViGEmBus', vigembus))


class Installer:
    def __init__(self, settings):
        self.s = settings

    def warn(self, text):
        if text not in self.s.warnings:
            self.s.warnings.append(text)

    def preflight(self):
        s = self.s
        if os.name != 'nt':
            raise StageError('Este assistente requer Windows 10/11 de 64 bits.')
        if not s.root.is_absolute() or not s.backup.is_absolute():
            raise StageError('Escolha pastas com caminhos absolutos.')
        if not s.root.anchor or not Path(s.root.anchor).exists():
            raise StageError('A unidade de destino não existe. Escolha outra pasta raiz.')
        if len(s.password) < 12:
            raise StageError('Use uma senha de pelo menos 12 caracteres.')
        for path in (s.backup, s.root, s.user, s.tdf, s.roaming):
            reject_links(path)
        # Impede cópia recursiva sobre a própria origem e sobre diretórios de perfil.
        for origin in (s.root, s.user):
            a, b = s.backup.resolve(), origin.resolve()
            if a.is_relative_to(b) or b.is_relative_to(a):
                raise StageError('O backup deve ficar fora da raiz e da pasta do usuário.')
        no_orca()
        if s.mode == 'save':
            if s.backup.exists() and any(s.backup.iterdir()):
                raise StageError('Para salvar, escolha uma pasta nova e vazia.')
            if not s.tdf.is_dir():
                raise StageError('A instalação Time de Fora não foi encontrada neste usuário.')
        else:
            verify_manifest(s.backup)
            # Validar senha e nomes ANTES de copiar qualquer arquivo.
            values = unseal((s.backup / 'segredos.tdfvault').read_bytes(), s.password)
            if not {'db-password.dpapi', 'api-app-secret.dpapi', 'deletion-hmac-key.dpapi', 'tunnel-token.dpapi'}.issubset(values):
                raise StageError('Cofre sem todos os segredos essenciais. Refaça o backup completo.')
            required = ['Timedefora/Iniciar-Tudo.ps1', 'Timedefora/Iniciar-Api.ps1',
                        'Timedefora/Api-Supervisor.ps1', 'Timedefora/requirements-agente.txt',
                        'Timedefora/Configurar-Inicio-Automatico.ps1', 'caminhos-origem.txt']
            if any(not (s.backup / name).is_file() for name in required):
                raise StageError('Backup incompleto: faltam scripts ou requirements do Time de Fora.')

    def restore(self):
        s = self.s
        # Revalidar em cada tentativa; nenhuma marca persistente de sucesso é confiável.
        verify_manifest(s.backup)
        no_orca()
        destinations = [('Timedefora', s.tdf), ('LocadoraOnline', s.root),
                        ('orca-roaming', s.roaming / 'orca'), ('dot-orca', s.user / '.orca')]
        destinations += [(f'ias/{name}', s.user / name) for name in ('.claude', '.codex', '.gemini')]
        destinations += [(f'git-ssh/{name}', s.user / name) for name in ('.ssh', '.config')]
        for sub, dest in destinations:
            copy_tree(s.backup / sub, dest, preserve_newer=True)
        for p in (s.backup / 'ias').glob('.claude.json*'):
            if p.is_file():
                restore_file(p, s.user / p.name)
        config = s.backup / 'git-ssh/.gitconfig'
        if config.is_file():
            restore_file(config, s.user / '.gitconfig')

    def secrets(self):
        s = self.s
        values = unseal((s.backup / 'segredos.tdfvault').read_bytes(), s.password)
        required = {'db-password.dpapi', 'api-app-secret.dpapi', 'deletion-hmac-key.dpapi', 'tunnel-token.dpapi'}
        if not required.issubset(values):
            raise StageError('Cofre sem todos os segredos essenciais. Refaça o backup completo.')
        s.tdf.mkdir(parents=True, exist_ok=True)
        for name, value in values.items():
            if name in psn.FILES:       # contas do agente: recriadas depois do clone
                continue
            path = s.tdf / name
            temp = path.with_suffix('.dpapi.tmp')
            temp.write_text(protect_secret(value), encoding='ascii')
            temp.replace(path)

    def psn_logins(self):
        s = self.s
        values = unseal((s.backup / 'segredos.tdfvault').read_bytes(), s.password)
        if not any(name in values for name in psn.FILES):
            self.warn('O backup não traz logins PSN: faça o login Sony novamente no painel.')
            return
        psn.restore(s.repo, values)

    def paths(self):
        s = self.s
        old = (s.backup / 'caminhos-origem.txt').read_text(encoding='utf-8-sig').splitlines()
        if len(old) != 2 or not all(old):
            raise BackupError('caminhos-origem.txt inválido.')
        # Somente arquivos restaurados; não reescreve repositório nem produção.
        remap_tree(s.tdf, [(old[0], str(s.user)), (old[1], str(s.root))])

    def tools(self):
        packages = [('Git.Git', 'git'), ('GitHub.cli', 'gh'), ('Python.Python.3.11', None),
                    ('Python.Python.3.14', None), ('OpenJS.NodeJS.LTS', 'node'),
                    ('Cloudflare.cloudflared', 'cloudflared')]
        for package, executable in packages:
            if executable and shutil.which(executable):
                continue
            command(['winget', 'install', '--id', package, '-e', '--silent',
                     '--accept-package-agreements', '--accept-source-agreements', '--disable-interactivity'],
                    (0, -1978335189, 2316632107))
        self.remote_play_tools()
        # O processo atual não herda o PATH atualizado pelo winget.
        import winreg
        paths = []
        for hive, key in [(winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'),
                          (winreg.HKEY_CURRENT_USER, r'Environment')]:
            with winreg.OpenKey(hive, key) as handle:
                paths.append(os.path.expandvars(winreg.QueryValueEx(handle, 'Path')[0]))
        os.environ['PATH'] = ';'.join(paths) + ';' + os.environ.get('PATH', '')

    def remote_play_tools(self):
        """Usados só por algumas rotas de console: falha vira aviso, não interrompe a preparação."""
        for package, present in REMOTE_PLAY_TOOLS:
            if present():
                continue
            try:
                command(['winget', 'install', '--id', package, '-e', '--silent',
                         '--accept-package-agreements', '--accept-source-agreements',
                         '--disable-interactivity'], (0, -1978335189, 2316632107))
            except StageError:
                pass
            if not present():
                self.warn(f'Instale manualmente (ou reinicie e confira): winget install --id {package} -e')

    def clone(self):
        s = self.s
        if (s.repo / '.git').exists():
            command(['git', '-C', s.repo, 'rev-parse', '--is-inside-work-tree'])
            return
        if s.repo.exists() and any(s.repo.iterdir()):
            raise StageError('A pasta locaplay já contém arquivos sem Git. Escolha outra raiz.')
        bundle = s.backup / 'locaplay.bundle'
        s.root.mkdir(parents=True, exist_ok=True)
        command(['git', 'clone', bundle if bundle.is_file() else REPO, s.repo])
        command(['git', '-C', s.repo, 'remote', 'set-url', 'origin', REPO])

    def environments(self):
        s = self.s
        # O backup pode conter requirements anteriores à correção de mídia.
        # Assim como Preparar-Pc-Novo.ps1, derive sempre do código clonado.
        source = s.repo / 'agent/requirements.txt'
        if not source.is_file():
            raise StageError('Requirements do agente ausente no código clonado.')
        requirements = '\n'.join(line for line in source.read_text(encoding='utf-8-sig').splitlines()
                                 if not line.lstrip().startswith('vgamepad')) + '\n'
        s.tdf.mkdir(parents=True, exist_ok=True)
        (s.tdf / 'requirements-agente.txt').write_text(requirements, encoding='utf-8')
        for version, name, req in [('3.11', 'agent-venv', s.tdf / 'requirements-agente.txt'),
                                   ('3.14', 'api-venv', s.repo / 'backend/requirements.txt')]:
            if not req.is_file():
                raise StageError('Requirements ausente. Confira backup e código clonado.')
            directory = s.tdf / name
            python = directory / 'Scripts/python.exe'
            if not python.is_file():
                command(['py', f'-{version}', '-m', 'venv', directory])
            command([python, '-c', f'import sys; assert sys.version_info[:2] == tuple(map(int, "{version}".split(".")))'])
            command([python, '-m', 'pip', 'install', '-r', req, '--disable-pip-version-check'])
        cloud = s.tdf / 'cloudflared.exe'
        if not cloud.is_file():
            found = shutil.which('cloudflared')
            if not found:
                raise StageError('cloudflared não foi encontrado após a instalação.')
            shutil.copy2(found, cloud)
        if not (s.repo / 'agent/painel/__main__.py').is_file():
            raise StageError('O código clonado não inclui o painel Time de Fora.')

    def power(self):
        for option in ('standby-timeout-ac', 'monitor-timeout-ac', 'hibernate-timeout-ac'):
            command(['powercfg', '/change', option, '0'])

    def startup(self):
        # Equivalente ao Configurar-Inicio-Automatico.ps1, sem Read-Host e sem substituir segredos.
        script = Path(__file__).with_name('register-startup.ps1')
        command(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                 '-File', script, '-TdfDirectory', self.s.tdf])

    def start(self):
        command(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                 '-File', Path(__file__).with_name('start-system.ps1'), '-TdfDirectory', self.s.tdf])

    def health(self):
        for _ in range(60):
            try:
                with urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3) as response:
                    if response.status == 200:
                        return
            except OSError:
                pass
            time.sleep(5)
        raise StageError('A API não respondeu em 5 minutos. Confira os logs locais antes de repetir.')

    def save(self):
        s = self.s
        no_orca()
        s.backup.mkdir(parents=True, exist_ok=True)
        cache = ('Cache', 'Code Cache', 'GPUCache', 'DawnGraphiteCache', 'DawnWebGPUCache',
                 'ShaderCache', 'GrShaderCache', 'Crashpad', 'logs')
        copy_tree(s.tdf, s.backup / 'Timedefora', ('agent-venv', 'api-venv', 'logs', '__pycache__'), ('*.dpapi', '*.dpapi.tmp'))
        for name in ('_orchestrator', 'planos', 'prompts', 'regressivo', 'bancada', 'diagnosticos',
                     'anexos-cards', 'auditoria_chatgpt', 'local', '_LocaPlay_Backups', 'Portatil'):
            copy_tree(s.root / name, s.backup / 'LocadoraOnline' / name)
        copy_tree(s.roaming / 'orca', s.backup / 'orca-roaming', cache)
        copy_tree(s.user / '.orca', s.backup / 'dot-orca')
        for name in ('.claude', '.codex', '.gemini'):
            copy_tree(s.user / name, s.backup / 'ias' / name,
                      ('cache', 'paste-cache', 'shell-snapshots', 'telemetry', 'tmp', 'log', 'logs'))
        for name in ('.ssh', '.config'):
            copy_tree(s.user / name, s.backup / 'git-ssh' / name, ('Cache', 'cache'))
        singles = [(p, s.backup / 'ias' / p.name) for p in s.user.glob('.claude.json*') if p.is_file()]
        singles += [(s.user / '.gitconfig', s.backup / 'git-ssh/.gitconfig'),
                    (s.root / 'limpar-para-backup.ps1', s.backup / 'LocadoraOnline/limpar-para-backup.ps1')]
        for source, target in singles:
            if source.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
        if (s.repo / '.git').exists():
            command(['git', '-C', s.repo, 'bundle', 'create', s.backup / 'locaplay.bundle', '--all'])
        command(['winget', 'export', '-o', s.backup / 'programas.json', '--accept-source-agreements'])
        values = {p.name: read_secret(p) for p in s.tdf.glob('*.dpapi') if p.name not in psn.FILES}
        logins, unreadable = psn.export(s.repo)
        values.update(logins)
        for filename in unreadable:
            self.warn(f'{filename} não abre neste usuário do Windows e ficou fora do backup: '
                      'refaça o login Sony antes de salvar.')
        if not logins and not unreadable:
            self.warn('Nenhum login PSN encontrado no agente; o backup não os contém.')
        vault = seal(values, s.password)
        unseal(vault, s.password)
        (s.backup / 'segredos.tdfvault').write_bytes(vault)
        (s.backup / 'caminhos-origem.txt').write_text(f'{s.user}\n{s.root}\n', encoding='utf-8-sig')
        # Nada no backup é alterado depois do manifesto.
        write_manifest(s.backup)
        verify_manifest(s.backup)

    def steps(self):
        if self.s.mode == 'save':
            return [('Conferir pastas e fechar Orca', self.preflight), ('Salvar tudo e conferir integridade', self.save)]
        return [('Conferir backup e senha', self.preflight), ('Restaurar arquivos', self.restore),
                ('Recriar segredos para este usuário', self.secrets), ('Ajustar caminhos', self.paths),
                ('Instalar ferramentas', self.tools), ('Preparar código do Time de Fora', self.clone),
                ('Recriar logins PSN para este usuário', self.psn_logins),
                ('Criar ambientes e conferir painel', self.environments), ('Configurar energia', self.power),
                ('Registrar início automático', self.startup), ('Iniciar sistema', self.start),
                ('Aguardar API responder', self.health)]


class Runner:
    def __init__(self, steps):
        self.steps = steps
        self.completed = 0

    def run(self, notify):
        while self.completed < len(self.steps):
            index = self.completed
            name, action = self.steps[index]
            notify(index, 'Executando')
            try:
                action()
            except (StageError, BackupError, VaultError) as exc:
                notify(index, str(exc))
                return False
            except Exception:
                # Inclusive nomes de arquivo podem conter segredo; erro externo nunca é exibido.
                notify(index, 'Falha nesta etapa. Confira permissões, backup e ferramentas e tente novamente.')
                return False
            notify(index, 'OK')
            self.completed += 1
        return True
