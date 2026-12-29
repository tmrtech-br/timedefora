"""Etapas explícitas; falhas interrompem dependentes e podem ser repetidas."""
from dataclasses import dataclass, field
from datetime import datetime
from fnmatch import fnmatch
from pathlib import Path
import base64
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request

from installer import pack, plan, psn, system
from installer.files import BackupError, inventory, reject_links, remap_file, remap_tree, safe_file, verify_manifest
from installer.vault import DpapiKeyError, VaultError, dpapi, protect_secret, unseal

REPO = 'https://github.com/tmrtech-br/timedefora.git'
ESSENTIAL = ('db-password.dpapi', 'api-app-secret.dpapi', 'deletion-hmac-key.dpapi', 'tunnel-token.dpapi')
REQUIRED = ('tdf/Iniciar-Tudo.ps1', 'tdf/Iniciar-Api.ps1', 'tdf/Api-Supervisor.ps1', 'agent/config.json')
NOT_INCLUDED = ('O banco de dados (Supabase, na nuvem) não entra neste backup. '
                'Arquivos guardados só na nuvem também não.')
AGY_NOTE = ('O cofre do Antigravity e sessões presas ao Windows antigo não abrem após formatar: '
            'faça novo login no Orca e no AGY.')
COMODO = 'agent/remoteplay/psn/certs/comodo_rsa_dv_secure_server_ca.pem'
MANUAL = ('Executar "gh auth login" e instalar Orca, Claude Code, Codex e AGY quando ausentes.\n'
          'Refazer logins: GitHub CLI, Orca, Claude, Codex e Gemini.\n'
          'Deixar a rede do Windows como Privada: a regra de firewall não vale em rede Pública.\n'
          'Reconectar integrações e conferir túnel/DNS.\n'
          'Instalar drivers de GPU, captura e controle; conferir ViGEmBus, chiaki-ng (refazer pareamento '
          'se o registro não estava no backup) e PS Remote Play.\n'
          'Refazer o login Sony das contas PSN que o painel pedir.\n'
          'Validar consoles e acesso externo com o responsável.\n'
          'Para recriar o ambiente de teste local em PC novo: executar scripts/ci-local.ps1 -SetupOnly '
          'em um worktree (baixa PostgreSQL 16 portátil e recria o venv Python 3.12).\n'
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
        return True
    return False


def no_orca():
    try:
        ps("if (Get-Process -Name 'Orca*' -ErrorAction SilentlyContinue) { exit 9 }")
    except StageError as exc:
        if '(código 9)' in str(exc):
            raise StageError('O Orca está aberto. Feche o Orca completamente antes de criar ou restaurar '
                             'um backup Full.') from None
        raise


@dataclass
class Hooks:
    """Ganchos opcionais para reutilizar o motor sem efeitos colaterais no painel/testes."""
    no_orca: object = None
    command: object = None
    ps: object = None
    start_services: object = None
    check_health: object = None
    probe_service: object = None
    elevate_firewall: object = None
    can_start_services: object = None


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
    scope: str = 'sistema'          # 'sistema' ou 'full' (Sistema + Orca)
    confirmed: bool = False         # o usuário aceitou substituir arquivos existentes
    overwrite_newer_secrets: bool = False   # confirmação explícita para sobrescrever .dpapi mais novos
    result: Path = None             # arquivo criado ao salvar
    report: str = ''                # conferência pós-restauração
    progress: object = field(default=None, repr=False)   # recebe 0..100 durante a cópia
    missing: list = field(default_factory=list)   # partes fora do backup: resultado parcial
    preserved_newer: list = field(default_factory=list)  # arquivos mais novos no PC mantidos na restauração
    allow_elevation: bool = True    # False no painel: não faz auto-elevação (UAC)
    start_services: bool = True     # False no painel sem confirmação explícita
    check_api: bool = True          # False no painel sem confirmação explícita ou em testes
    windows_password: str = field(default='', repr=False)

    @property
    def tdf(self):
        return self.local / 'Timedefora'

    @property
    def test_env(self):
        return self.local / 'TimedeforaTest'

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


def header_list(names):
    """Cabeçalho tem tamanho limitado; a lista completa vai dentro da parte cifrada."""
    short = [name[:200] for name in names[:100]]
    if len(names) > 100:
        short.append(f'e mais {len(names) - 100} item(ns)')
    return short


class Installer:
    def __init__(self, settings, hooks=None):
        self.s = settings
        self.hooks = hooks or Hooks()
        self.header = {}
        self.meta = {}
        self.meta_mtimes = {}
        self.entries = {}
        self.newer_files = []
        self.newer_secrets = []
        self.chiaki_status = None
        self.skip_startup = False

    def _no_orca(self):
        fn = self.hooks.no_orca if self.hooks.no_orca is not None else no_orca
        return fn()

    def _command(self, args, accepted=(0,), timeout=3600):
        fn = self.hooks.command if self.hooks.command is not None else command
        return fn(args, accepted=accepted, timeout=timeout)

    def _ps(self, script, *args):
        fn = self.hooks.ps if self.hooks.ps is not None else ps
        return fn(script, *args)

    def _probe_service(self, url):
        fn = self.hooks.probe_service if self.hooks.probe_service is not None else system.responds
        return fn(url)

    def _can_start_services(self):
        fn = self.hooks.can_start_services
        if fn is None:
            return True, ''
        res = fn()
        if isinstance(res, tuple):
            return bool(res[0]), str(res[1] or '')
        return bool(res), '' if res else 'Início de serviços bloqueado pela política de segurança.'

    def warn(self, text):
        if text not in self.s.warnings:
            self.s.warnings.append(text)

    def absent(self, text):
        if text not in self.s.missing:
            self.s.missing.append(text)

    def note_preserved_newer(self, name):
        if name not in self.s.preserved_newer:
            self.s.preserved_newer.append(name)

    def backup_timestamp(self):
        """Epoch UTC inequívoco do backup (independe do fuso do PC); None quando incerto."""
        created = self.header.get('created')
        if isinstance(created, str):
            try:
                parsed = datetime.fromisoformat(created)
                if parsed.tzinfo is not None:
                    return parsed.timestamp()
            except ValueError:
                pass
        mtime = self.meta_mtimes.get('segredos.json')
        if isinstance(mtime, (int, float)) and not isinstance(mtime, bool) and mtime > 0:
            return float(mtime)
        return None

    def secret_mtime(self, secret):
        mtime = secret.get('mtime') if isinstance(secret, dict) else None
        if isinstance(mtime, (int, float)) and not isinstance(mtime, bool):
            return float(mtime)
        return self.backup_timestamp()

    @staticmethod
    def _needs_secret_confirmation(path, mtime):
        """Na dúvida (sem data UTC confiável) ou quando local é mais novo, exige confirmação explícita."""
        if not path.is_file():
            return False
        if mtime is None:
            return True
        return path.stat().st_mtime > mtime + 2

    @property
    def packed(self):
        """Backup em arquivo único cifrado; pasta = formato antigo do Salvar-Tudo.ps1."""
        return self.s.backup.is_file()

    def preflight(self):
        s = self.s
        if os.name != 'nt':
            raise StageError('Este assistente requer Windows 10/11 de 64 bits.')
        if s.scope not in plan.SCOPES:
            raise StageError('Escolha o modo Sistema ou Full.')
        if not s.root.is_absolute() or not s.backup.is_absolute():
            raise StageError('Escolha pastas com caminhos absolutos.')
        if not s.root.anchor or not Path(s.root.anchor).exists():
            raise StageError('A unidade de destino não existe. Escolha outra pasta raiz.')
        if plan.is_remote(s.backup):
            raise StageError('O backup é somente local: escolha um disco deste PC ou uma unidade externa.')
        if len(s.password) < 12:
            raise StageError('Use uma senha de pelo menos 12 caracteres.')
        for path in (s.backup, s.root, s.user, s.tdf, s.test_env, s.roaming):
            reject_links(path)
        # Impede cópia recursiva sobre a própria origem e sobre diretórios de perfil.
        for origin in (s.root, s.user):
            a, b = s.backup.resolve(), origin.resolve()
            if a.is_relative_to(b) or b.is_relative_to(a):
                raise StageError('O backup deve ficar fora da raiz e da pasta do usuário.')
        if s.scope == 'full':
            self._no_orca()
        if s.mode == 'save':
            if s.backup.is_file():
                raise StageError('Escolha uma pasta de destino, não um arquivo.')
            if not s.tdf.is_dir():
                raise StageError('A instalação Time de Fora não foi encontrada neste usuário.')
            if s.scope == 'full' and not (s.roaming / 'orca').is_dir():
                raise StageError('Dados do Orca não encontrados: o backup Full ficaria incompleto.')
        elif self.packed:
            self.check_pack()
        else:
            self.check_folder()

    def check_folder(self):
        s = self.s
        verify_manifest(s.backup)
        # Validar senha e nomes ANTES de copiar qualquer arquivo.
        values = unseal((s.backup / 'segredos.tdfvault').read_bytes(), s.password)
        if not set(ESSENTIAL).issubset(values):
            raise StageError('Cofre sem todos os segredos essenciais. Refaça o backup completo.')
        required = ['Timedefora/Iniciar-Tudo.ps1', 'Timedefora/Iniciar-Api.ps1',
                    'Timedefora/Api-Supervisor.ps1', 'Timedefora/requirements-agente.txt',
                    'Timedefora/Configurar-Inicio-Automatico.ps1', 'caminhos-origem.txt']
        if any(not (s.backup / name).is_file() for name in required):
            raise StageError('Backup incompleto: faltam scripts ou requirements do Time de Fora.')
        if s.scope == 'full' and not (s.backup / 'orca-roaming').is_dir():
            raise StageError('Este backup não traz o Orca: restaure no modo Sistema.')
        occupied = [s.tdf] + ([s.roaming / 'orca', s.user / '.claude'] if s.scope == 'full' else [])
        if not s.confirmed and any(p.is_dir() and any(p.iterdir()) for p in occupied):
            raise StageError('Já existem arquivos neste PC. Confirme a substituição antes de restaurar.')

    def load(self):
        """Confere o backup inteiro (senha, integridade, modo) sem gravar nada."""
        s = self.s
        header, self.entries, meta, self.meta_mtimes = pack.verify_with_meta_times(s.backup, s.password)
        self.header = header
        if s.scope == 'full' and header['mode'] != 'full':
            raise StageError('Este é um backup Sistema: não há Orca para restaurar. Escolha o modo Sistema.')
        try:
            self.meta = {name: json.loads(meta[f'{name}.json']) for name in ('meta', 'segredos')}
        except (KeyError, ValueError):
            raise BackupError('Backup incompleto: faltam informações internas.') from None
        for name in ('freeze-agent', 'freeze-api', 'freeze-test'):
            self.meta[name] = meta.get(f'{name}.txt', b'').decode('utf-8')
        if not set(ESSENTIAL).issubset(self.meta['segredos']['dpapi']):
            raise StageError('Backup sem todos os segredos essenciais. Gere um backup completo.')
        if any(name not in self.entries for name in REQUIRED):
            raise StageError('Backup incompleto: faltam scripts ou a configuração do agente.')

    def targets(self):
        """(nome no backup, item, destino) do que o modo escolhido grava."""
        wanted = {item.key for item in plan.items_for(self.s.scope)}
        for name in self.entries:
            if name == '_meta/locaplay.bundle':
                continue
            item, relative = plan.item_of(name)
            if item is None:
                raise BackupError('Backup de versão incompatível: conteúdo desconhecido.')
            if item.key in wanted:
                yield name, item, self.target(item, relative)

    def target(self, item, relative):
        if item.only and ('/' in relative or not any(
                fnmatch(relative.lower(), pattern.lower()) for pattern in item.only)):
            raise BackupError('Caminho inseguro no backup.')
        return safe_file(plan.long_path(item.root(self.s)), relative)

    def preview(self):
        """Para a confirmação: quantos arquivos serão criados, substituídos e preservados."""
        self.load()
        counts = {'novos': 0, 'substituidos': 0, 'preservados': 0, 'segredos_mais_novos': 0}
        needed = {}
        self.newer_files = []
        self.newer_secrets = []
        for name, item, target in self.targets():
            size, mtime = self.entries[name]
            if not target.exists():
                counts['novos'] += 1
            else:
                current = target.stat()
                if current.st_size == size and abs(current.st_mtime - mtime) < 2:
                    continue
                if current.st_mtime > mtime + 2:
                    counts['preservados'] += 1
                    self.newer_files.append(name)
                    continue
                counts['substituidos'] += 1
            anchor = item.root(self.s).anchor
            needed[anchor] = needed.get(anchor, 0) + size
        for relative, secret in self.meta['segredos']['dpapi'].items():
            path = safe_file(self.s.tdf, relative)
            if path.suffix != '.dpapi':
                raise BackupError('Caminho inseguro no backup.')
            if not path.is_file():
                counts['novos'] += 1
            elif self._needs_secret_confirmation(path, self.secret_mtime(secret)):
                counts['preservados'] += 1
                counts['segredos_mais_novos'] += 1
                self.newer_secrets.append(f'tdf/{relative}')
            else:
                counts['substituidos'] += 1
        return counts, needed

    def preview_folder(self):
        """Inspeção leve de pasta antiga: o cofre não guarda data por segredo, então todo .dpapi local avisa."""
        self.newer_files = []
        self.newer_secrets = []
        vault_path = self.s.backup / 'segredos.tdfvault'
        if not vault_path.is_file():
            return None
        try:
            values = unseal(vault_path.read_bytes(), self.s.password)
        except (VaultError, OSError):
            return None
        for name in values:
            if name in psn.FILES:
                continue
            path = safe_file(self.s.tdf, name)
            if path.is_file():
                self.newer_secrets.append(f'tdf/{name}')
        return None

    def check_pack(self):
        counts, needed = self.preview()
        for anchor, size in needed.items():
            if shutil.disk_usage(anchor).free < size + 200 * 1024 * 1024:
                raise StageError(f'Espaço insuficiente em {anchor} para restaurar.')
        to_replace = counts['substituidos'] + (counts['segredos_mais_novos'] if self.s.overwrite_newer_secrets else 0)
        if to_replace and not self.s.confirmed:
            raise StageError(f'{to_replace} arquivo(s) existentes serão substituídos. '
                             'Confirme a substituição antes de restaurar.')

    def extract(self, late):
        s = self.s
        if not self.entries:
            self.load()
        wanted = {name: target for name, item, target in self.targets() if item.late == late}
        if not late and '_meta/locaplay.bundle' in self.entries:
            wanted['_meta/locaplay.bundle'] = s.root / '_restauracao-locaplay.bundle'

        total = sum(self.entries.get(name, (0, 0))[0] for name in wanted)
        done = 0

        def visit(info, stream):
            nonlocal done
            target = wanted.get(info.name)
            if target is None:
                return
            reject_links(target.parent)
            reject_links(target)
            temp = target.with_name(target.name + '.tdf-tmp')
            try:
                if target.exists():
                    current = target.stat()
                    # Mais novo no PC é preservado.
                    if current.st_mtime > info.mtime + 2:
                        self.note_preserved_newer(info.name)
                        return
                    os.chmod(target, current.st_mode | stat.S_IWRITE)
                target.parent.mkdir(parents=True, exist_ok=True)
                with temp.open('wb') as output:
                    shutil.copyfileobj(stream, output, pack.CHUNK)
                os.utime(temp, (info.mtime, info.mtime))
                os.replace(temp, target)
                done += info.size
                self.advance(done, total)
            except OSError:
                raise StageError(f'Não foi possível gravar {info.name}. Confira permissões e espaço.') from None
            finally:
                temp.unlink(missing_ok=True)

        pack.walk(s.backup, s.password, visit)

    def _legacy_newer(self, source, dest, label_prefix, excluded=()):
        if not source.is_dir() or not dest.is_dir():
            return
        skip = {name.lower() for name in excluded}
        for item in sorted(source.rglob('*')):
            if not item.is_file():
                continue
            rel = item.relative_to(source)
            if any(part.lower() in skip for part in rel.parts[:-1]):
                continue
            target = dest / rel
            if target.is_file() and target.stat().st_mtime_ns > item.stat().st_mtime_ns:
                self.note_preserved_newer(f'{label_prefix}/{rel.as_posix()}')

    def restore(self):
        s = self.s
        if s.scope == 'full':
            self._no_orca()
        s.preserved_newer.clear()
        if self.packed:
            self.load()       # revalidar em cada tentativa
            self.extract(late=False)
            return
        # Revalidar em cada tentativa; nenhuma marca persistente de sucesso é confiável.
        verify_manifest(s.backup)
        config_excluded = () if s.scope == 'full' else ('orca',)
        destinations = [('Timedefora', s.tdf, ()),
                        ('git-ssh/.ssh', s.user / '.ssh', ()),
                        ('git-ssh/.config', s.user / '.config', config_excluded)]
        if s.scope == 'full':
            destinations += [('LocadoraOnline', s.root, ()), ('orca-roaming', s.roaming / 'orca', ()),
                             ('dot-orca', s.user / '.orca', ())]
            destinations += [(f'ias/{name}', s.user / name, ()) for name in ('.claude', '.codex', '.gemini')]
        for sub, dest, excluded in destinations:
            src = s.backup / sub
            self._legacy_newer(src, dest, sub, excluded)
            if excluded:
                copy_tree(src, dest, excluded=excluded, preserve_newer=True)
            else:
                copy_tree(src, dest, preserve_newer=True)
        if s.scope == 'full':
            for p in (s.backup / 'ias').glob('.claude.json*'):
                if p.is_file() and not restore_file(p, s.user / p.name):
                    self.note_preserved_newer(f'ias/{p.name}')
        config = s.backup / 'git-ssh/.gitconfig'
        if config.is_file() and not restore_file(config, s.user / '.gitconfig'):
            self.note_preserved_newer('git-ssh/.gitconfig')

    def secrets(self):
        s = self.s
        if self.packed:
            if not self.entries:
                self.load()
            for relative, secret in self.meta['segredos']['dpapi'].items():
                path = safe_file(s.tdf, relative)
                if path.suffix != '.dpapi':
                    raise BackupError('Caminho inseguro no backup.')
                reject_links(path)
                mtime = self.secret_mtime(secret)
                if self._needs_secret_confirmation(path, mtime):
                    if not s.overwrite_newer_secrets:
                        self.note_preserved_newer(f'tdf/{relative}')
                        continue
                    if not s.confirmed:
                        raise StageError('Existem segredos (.dpapi) mais novos ou sem data confiável no backup. '
                                         'Confirme explicitamente antes de sobrescrever.')
                protected = dpapi(base64.b64decode(secret['data']))
                path.parent.mkdir(parents=True, exist_ok=True)
                temp = path.with_suffix('.dpapi.tmp')
                temp.write_bytes(protected.hex().encode('ascii') if secret['format'] == 'hex' else protected)
                if mtime is not None and mtime > 0:
                    os.utime(temp, (mtime, mtime))
                temp.replace(path)
            return
        vault_path = s.backup / 'segredos.tdfvault'
        values = unseal(vault_path.read_bytes(), s.password)
        if not set(ESSENTIAL).issubset(values):
            raise StageError('Cofre sem todos os segredos essenciais. Refaça o backup completo.')
        s.tdf.mkdir(parents=True, exist_ok=True)
        for name, value in values.items():
            if name in psn.FILES:       # contas do agente: recriadas depois do clone
                continue
            path = safe_file(s.tdf, name)
            reject_links(path)
            # Cofre legado não registra a data de cada segredo (copiar a pasta renova o mtime do arquivo).
            if path.is_file():
                if not s.overwrite_newer_secrets:
                    self.note_preserved_newer(f'tdf/{name}')
                    continue
                if not s.confirmed:
                    raise StageError('Existem segredos (.dpapi) neste PC e a pasta antiga não tem data por segredo. '
                                     'Confirme explicitamente antes de sobrescrever.')
            temp = path.with_suffix('.dpapi.tmp')
            temp.write_text(protect_secret(value), encoding='ascii')
            temp.replace(path)

    def psn_logins(self):
        s = self.s
        if self.packed:
            if not self.entries:
                self.load()
            values = self.meta['segredos']['psn']
        else:
            values = unseal((s.backup / 'segredos.tdfvault').read_bytes(), s.password)
        if not any(name in values for name in psn.FILES):
            self.warn('O backup não traz logins PSN: faça o login Sony novamente no painel.')
            return
        psn.restore(s.repo, values)

    def origin(self):
        """(usuário, raiz) do PC de onde veio o backup."""
        if self.packed:
            if not self.entries:
                self.load()
            return [self.meta['meta']['user'], self.meta['meta']['root']]
        old = (self.s.backup / 'caminhos-origem.txt').read_text(encoding='utf-8-sig').splitlines()
        if len(old) != 2 or not all(old):
            raise BackupError('caminhos-origem.txt inválido.')
        return old

    def paths(self):
        s = self.s
        old = self.origin()
        mapping = [(old[0], str(s.user)), (old[1], str(s.root))]
        # Somente arquivos restaurados; não reescreve repositório nem produção.
        remap_tree(s.tdf, mapping)
        if s.test_env.is_dir():
            remap_tree(s.test_env, mapping, skip_dirs=plan.TEST_ENV_SKIP_DIRS)
        freeze_test = self.meta.get('freeze-test', '')
        if freeze_test:
            s.test_env.mkdir(parents=True, exist_ok=True)
            lock_target = s.test_env / 'freeze-test.txt'
            if not lock_target.is_file():
                lock_target.write_text(freeze_test, encoding='utf-8')

    def repo_files(self):
        """config.json, perfis e .env entram depois do clone (o clone exige pasta vazia)."""
        if not self.packed:
            return
        self.extract(late=True)
        s = self.s
        config = s.repo / 'agent/config.json'
        if config.is_file():
            old = self.origin()
            remap_file(config, [(old[0], str(s.user)), (old[1], str(s.root))])

    def tools(self):
        packages = [('Git.Git', 'git'), ('GitHub.cli', 'gh'), ('Python.Python.3.11', None),
                    ('Python.Python.3.12', None), ('Python.Python.3.14', None),
                    ('OpenJS.NodeJS.LTS', 'node'), ('Cloudflare.cloudflared', 'cloudflared')]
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
            (s.root / '_restauracao-locaplay.bundle').unlink(missing_ok=True)
            return
        if s.repo.exists() and any(s.repo.iterdir()):
            raise StageError('A pasta locaplay já contém arquivos sem Git. Escolha outra raiz.')
        temporary = s.root / '_restauracao-locaplay.bundle'
        bundle = temporary if self.packed else s.backup / 'locaplay.bundle'
        s.root.mkdir(parents=True, exist_ok=True)
        command(['git', 'clone', bundle if bundle.is_file() else REPO, s.repo])
        command(['git', '-C', s.repo, 'remote', 'set-url', 'origin', REPO])
        if self.packed:
            temporary.unlink(missing_ok=True)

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
            self.install(python, req, name.split('-')[0])
        cloud = s.tdf / 'cloudflared.exe'
        if not cloud.is_file():
            found = shutil.which('cloudflared')
            if not found:
                raise StageError('cloudflared não foi encontrado após a instalação.')
            shutil.copy2(found, cloud)
        if not (s.repo / 'agent/painel/__main__.py').is_file():
            raise StageError('O código clonado não inclui o painel Time de Fora.')

    def install(self, python, requirements, which):
        """Mesmas versões do PC antigo (lock), sem passar por cima do que o código fixa."""
        base = [python, '-m', 'pip', 'install', '-r', requirements]
        lock = self.meta.get(f'freeze-{which}', '')
        if lock:
            (self.s.tdf / f'lock-{which}.txt').write_text(lock, encoding='utf-8')
            pinned = self.s.tdf / f'restricoes-{which}.txt'
            pinned.write_text(system.constraints(lock, requirements.read_text(encoding='utf-8-sig')),
                              encoding='utf-8')
            try:
                command([*base, '-c', pinned, '--disable-pip-version-check'])
                return
            except StageError:
                self.warn(f'O lock do venv {which} não é compatível com o código atual: '
                          'instalado pelos requirements versionados.')
        command([*base, '--disable-pip-version-check'])

    def system_settings(self):
        """Variáveis, PATH e dono dos arquivos. Falhas viram aviso, não interrompem."""
        s = self.s
        try:
            saved = self.meta.get('meta', {}).get('env', {})
            gemini = [s.user / '.gemini/bin'] if s.scope == 'full' else []
            for name, (value, kind) in system.merge_env(saved, system.read_user_env(), gemini).items():
                system.write_user_env(name, value, kind)
        except OSError:
            self.warn('Não foi possível restaurar variáveis de ambiente e PATH: confira manualmente.')
        chiaki = self.meta.get('segredos', {}).get('chiaki')
        if chiaki:
            try:
                wrote = system.write_chiaki_reg(chiaki)
                if wrote is False:
                    self.chiaki_status = 'preserved'
                    self.note_preserved_newer(r'HKCU\Software\Chiaki')
                    self.warn(r'Registro do chiaki-ng (HKCU\Software\Chiaki) já existente neste PC foi mantido '
                              'sem mesclar; confira os consoles pareados.')
                else:
                    self.chiaki_status = 'restored'
            except (OSError, ValueError):
                self.chiaki_status = 'failed'
                self.warn(r'Não foi possível restaurar o registro do chiaki-ng (HKCU\Software\Chiaki): '
                          'refaça o pareamento no chiaki-ng se usar essa rota.')
        repo = s.repo.as_posix()
        known = system.capture(['git', 'config', '--global', '--get-all', 'safe.directory']) or ''
        if repo not in known.splitlines():
            try:
                command(['git', 'config', '--global', '--add', 'safe.directory', repo])
            except StageError:
                self.warn(f'Execute: git config --global --add safe.directory {repo}')

    def firewall(self):
        """Regra de entrada exige administrador (UAC); recusar ou bloquear auto-elevação vira aviso."""
        python = system.base_python(self.s.tdf / 'agent-venv/Scripts/python.exe')
        if not python:
            self.warn('Firewall não configurado: ambiente do agente indisponível.')
            return
        if not system.firewall_present():
            if not self.s.allow_elevation:
                self.warn('Regra de firewall ausente: o painel não eleva permissões automaticamente; '
                          'libere o python.exe do agente como administrador (somente entrada UDP, rede Privada).')
                return
            if self.hooks.elevate_firewall is not None:
                try:
                    self.hooks.elevate_firewall(python)
                except StageError:
                    pass
            else:
                quoted = python.replace("'", "''")
                body = Path(__file__).with_name('firewall.ps1').read_text(encoding='utf-8-sig')
                script = f"& {{\n{body}\n}} -Program '{quoted}'"
                encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
                try:
                    self._ps("Start-Process powershell.exe -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList "
                             f"'-NoProfile -NonInteractive -EncodedCommand {encoded}'")
                except StageError:
                    pass
        if not system.firewall_present():
            self.warn('Regra de firewall ausente: aceite o pedido de administrador ou libere o python.exe '
                      'do agente (somente entrada UDP, rede Privada).')

    def check_system(self):
        """Conferência final: relata o que ficou pendente, sem falhar a restauração."""
        s = self.s
        can_probe = bool(s.check_api) and self._can_start_services()[0]
        if can_probe:
            checks = [('API local (/health)', self._probe_service('http://127.0.0.1:8000/health'), ''),
                      ('Agente conectado', self._probe_service('http://127.0.0.1:8765/'), '')]
        else:
            checks = [('API local (/health)', False, 'consulta à API não executada automaticamente'),
                      ('Agente conectado', False, 'consulta ao agente não executada automaticamente')]
        for which in ('agent', 'api'):
            lock = self.meta.get(f'freeze-{which}', '')
            if not lock:
                checks.append((f'Versões do venv {which}', False, 'o backup não traz lock'))
                continue
            installed = system.freeze(s.tdf / f'{which}-venv/Scripts/python.exe')
            diff = ['venv indisponível'] if installed is None else system.differences(lock, installed)
            checks.append((f'Versões do venv {which}', not diff, '; '.join(diff[:8])))
        tasks = set(system.task_names())
        for name in sorted({system.MAIN_TASK, *self.meta.get('meta', {}).get('tasks', [])}):
            checks.append((f'Tarefa agendada "{name}"', name in tasks, ''))
        checks.append(('Regra de firewall', system.firewall_present(), ''))
        checks.append(('Configuração do agente', (s.repo / 'agent/config.json').is_file(), ''))
        checks.append(('Certificado intermediário COMODO', (s.repo / COMODO).is_file(), ''))
        try:
            logins, unreadable = psn.export(s.repo)
            ok = bool(logins) and not unreadable
        except (VaultError, OSError):
            ok = False
        checks.append(('Cofre PSN', ok, '' if ok else 'refaça o login Sony no painel'))
        checks.append(('Mídia e avatares', (s.tdf / 'media').is_dir(), ''))
        has_test_backup = any(name.startswith('tdf-test/') for name in self.entries) or bool(self.meta.get('freeze-test'))
        if has_test_backup:
            test_ok = (s.test_env / 'config.json').is_file() and (s.test_env / 'deps-manifest.json').is_file()
            checks.append(('Ambiente de teste local (config e dependências)', test_ok,
                           'rode scripts/ci-local.ps1 -SetupOnly em um worktree para recriar venv e PostgreSQL 16 portátil'
                           if test_ok else 'execute scripts/ci-local.ps1 -SetupOnly em um worktree'))
        if self.meta.get('segredos', {}).get('chiaki'):
            if self.chiaki_status == 'failed':
                checks.append(('Registro do chiaki-ng', False,
                               'falha ao restaurar; refaça o pareamento no chiaki-ng se usar essa rota'))
            elif self.chiaki_status == 'preserved':
                checks.append(('Registro do chiaki-ng', False,
                               'mantido o registro já existente neste PC sem mesclar; confira os consoles pareados'))
            else:
                chiaki_ok = system.chiaki_present()
                checks.append(('Registro do chiaki-ng', chiaki_ok,
                               '' if chiaki_ok else 'refaça o pareamento no chiaki-ng se usar essa rota'))
        absent = self.meta.get('meta', {}).get('missing', [])
        checks.append(('Backup de origem completo', not absent, '; '.join(absent)))
        preserved = sorted(s.preserved_newer)
        if preserved:
            self.warn(f'{len(preserved)} arquivo(s) mais novos que o backup foram mantidos; veja a lista no relatório.')
        manual = MANUAL + ('\n' + AGY_NOTE if s.scope == 'full' else '')
        s.report = system.report_text(checks, manual, preserved)
        try:
            (s.tdf / 'relatorio-restauracao.txt').write_text(s.report, encoding='utf-8-sig')
        except OSError:
            self.warn('Não foi possível gravar o relatório da restauração.')
        pending = [name for name, ok, _ in checks if not ok]
        if pending:
            self.warn('Pendências na conferência: ' + ', '.join(pending))

    def power(self):
        for option in ('standby-timeout-ac', 'monitor-timeout-ac', 'hibernate-timeout-ac'):
            command(['powercfg', '/change', option, '0'])

    def startup(self):
        if self.skip_startup or not self.s.allow_elevation:
            self.warn('Início automático não registrado; configure a tarefa manualmente com autorização.')
            return
        if not self.s.windows_password:
            raise StageError('Informe a senha da conta Windows para registrar o início automático.')
        self.require_startup_credential()
        script = Path(__file__).with_name('register-startup.ps1')
        payload = base64.b64encode(self.s.windows_password.encode('utf-8')) + b'\n'
        try:
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
                                     'Bypass', '-File', str(script), '-TdfDirectory', str(self.s.tdf)],
                                    input=payload, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            raise StageError('Não foi possível registrar a tarefa. Confira permissões e tente novamente.') from None
        finally:
            self.s.windows_password = ''
        if result.returncode == 10:
            self.warn('Tarefa de início já existente preservada; confira seus gatilhos, usuário e ação.')
        elif result.returncode:
            raise StageError('Não foi possível registrar a tarefa. Confira permissões e o direito de logon em lote.')

    def require_startup_credential(self):
        if not self.s.allow_elevation:
            self.skip_startup = True
            self.warn('Início automático não será registrado: informe uma senha Windows utilizável no aplicativo ou configure a tarefa manualmente.')
            return
        self.skip_startup = False
        if not system.is_elevated():
            self.s.windows_password = ''
            raise StageError('Abra o aplicativo como administrador antes de restaurar para registrar a tarefa de boot.')
        if not self.s.windows_password:
            self.skip_startup = True
            self.warn('Conta sem senha Windows informada: início automático não registrado; configure-o manualmente.')
            return
        try:
            code = system.validate_windows_password(self.s.windows_password)
        except OSError:
            code = -1
        if code:
            self.s.windows_password = ''
            if code == 1326:
                raise StageError('Senha da conta Windows incorreta. Informe a senha da conta, não o PIN.')
            if code == 1385:
                raise StageError('A conta Windows não tem direito de logon em lote; ajuste a política antes de restaurar.')
            if code in (1327, 1331):
                raise StageError('Conta Windows indisponível ou sem senha utilizável para logon em lote.')
            raise StageError('Não foi possível validar a conta Windows e o direito de logon em lote.')

    def start(self):
        if not self.s.start_services:
            self.warn('Serviços não foram iniciados automaticamente (requer confirmação explícita).')
            return
        allowed, reason = self._can_start_services()
        if not allowed:
            self.warn(reason or 'Início de serviços bloqueado por segurança.')
            return
        if self.hooks.start_services is not None:
            self.hooks.start_services(self.s.tdf)
            return
        self._command(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                       '-File', Path(__file__).with_name('start-system.ps1'), '-TdfDirectory', self.s.tdf])

    def health(self):
        if not (self.s.start_services and self.s.check_api):
            self.warn('Consulta à API não executada automaticamente.')
            return
        allowed, reason = self._can_start_services()
        if not allowed:
            self.warn(reason or 'Consulta à API bloqueada por segurança.')
            return
        if self.hooks.check_health is not None:
            self.hooks.check_health()
            return
        for _ in range(60):
            try:
                with urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3) as response:
                    if response.status == 200:
                        return
            except OSError:
                pass
            time.sleep(5)
        # Não interrompe: a conferência final precisa rodar e relatar a pendência.
        self.warn('A API não respondeu em 5 minutos. Confira os logs locais.')

    def dpapi_secrets(self):
        """Todos os .dpapi do sistema, abertos só em memória (vão para dentro do backup cifrado)."""
        s = self.s
        found = {}
        for path in sorted(s.tdf.rglob('*.dpapi')):
            relative = path.relative_to(s.tdf)
            if relative.parts[0] in ('agent-venv', 'api-venv', 'psn-pendente') or relative.name in psn.FILES:
                continue
            reject_links(path)
            raw = path.read_bytes()
            text = raw.removeprefix(b'\xef\xbb\xbf').strip()
            is_hex = bool(re.fullmatch(rb'(?:[0-9a-fA-F]{2})+', text))
            try:
                plain = dpapi(bytes.fromhex(text.decode('ascii')) if is_hex else raw, False)
            except DpapiKeyError:
                self.absent(f'{relative.as_posix()}: não abre neste usuário do Windows')
                continue
            found[relative.as_posix()] = {'format': 'hex' if is_hex else 'bin',
                                          'data': base64.b64encode(plain).decode('ascii'),
                                          'mtime': path.stat().st_mtime}
        if not set(ESSENTIAL).issubset(found):
            raise StageError('Faltam segredos essenciais (.dpapi): o backup ficaria incompleto.')
        return found

    def inventory(self):
        """O que entrará no backup, para mostrar antes de salvar."""
        entries, links = plan.collect(self.s)
        return plan.summary(entries), sum(e.size for e in entries), len(links)

    def locks(self):
        result = {}
        for which in ('agent', 'api'):
            python = self.s.tdf / f'{which}-venv/Scripts/python.exe'
            if not python.is_file():
                self.absent(f'Versões do venv {which}: ambiente ausente')
                continue
            lock = system.freeze(python)
            if not lock:
                raise StageError(f'Não foi possível registrar as versões do venv {which}.')
            result[which] = lock
        test_python = self.s.test_env / 'venv/Scripts/python.exe'
        if test_python.is_file():
            test_lock = system.freeze(test_python)
            if test_lock:
                result['test'] = test_lock
        return result

    def save(self):
        s = self.s
        if s.scope == 'full':
            self._no_orca()
        s.missing.clear()       # cada tentativa recalcula
        entries, links = plan.collect(s)
        for text in plan.missing(s.scope, entries):
            self.absent(text)
        for name in links:
            self.absent(f'{name}: atalho ou arquivo somente na nuvem, não incluído')
        names = {entry.name for entry in entries}
        missing = [name for name in REQUIRED if name not in names]
        if missing:
            raise StageError('Instalação incompleta, faltam: ' + ', '.join(missing))
        secrets = {'dpapi': self.dpapi_secrets()}
        secrets['psn'], unreadable = psn.export(s.repo)
        for filename in unreadable:
            self.absent(f'{filename}: não abre neste usuário do Windows, refaça o login Sony')
        if not secrets['psn'] and not unreadable:
            self.absent('Logins PSN: nada encontrado')
        try:
            chiaki = system.read_chiaki_reg()
            if chiaki:
                secrets['chiaki'] = chiaki
        except OSError:
            self.absent('Registro do chiaki-ng: não foi possível ler')
        locks = self.locks()
        try:
            env = system.read_user_env()
        except OSError:
            env = {}
            self.absent('Variáveis de ambiente: não foi possível ler')
        if not (s.repo / '.git').exists():
            self.absent('Código do locaplay: repositório sem Git, será preciso clonar do GitHub')
        total = sum(entry.size for entry in entries)
        s.backup.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(s.backup).free < total + 100 * 1024 * 1024:
            raise StageError(f'Espaço insuficiente no destino: são necessários até {total // 1024 ** 2 + 100} MB.')
        stamp = time.strftime('%Y%m%d-%H%M%S')
        target = s.backup / f'TimeDeFora-{s.scope}-{stamp}{pack.SUFFIX}'
        header = {'mode': s.scope, 'created': datetime.now().astimezone().isoformat(timespec='seconds'),
                  'files': len(entries), 'bytes': total,
                  'partial': bool(s.missing), 'missing': header_list(s.missing)}
        meta = {'user': str(s.user), 'root': str(s.root), 'env': env, 'tasks': system.task_names(),
                'missing': list(s.missing)}
        try:
            # %TEMP% local: nada em claro toca o disco de destino.
            with tempfile.TemporaryDirectory() as work:
                bundle = Path(work, 'locaplay.bundle')      # só código versionado, sem segredos
                if (s.repo / '.git').exists():
                    command(['git', '-C', s.repo, 'bundle', 'create', bundle, '--all'])
                with pack.PackWriter(target, s.password, header) as writer:
                    writer.add_bytes('_meta/meta.json', json.dumps(meta, ensure_ascii=False).encode('utf-8'))
                    writer.add_bytes('_meta/segredos.json', json.dumps(secrets, ensure_ascii=False).encode('utf-8'))
                    for which, lock in locks.items():
                        writer.add_bytes(f'_meta/freeze-{which}.txt', lock.encode('utf-8'))
                    if bundle.is_file():
                        writer.add_file('_meta/locaplay.bundle', bundle)
                    done = 0
                    for entry in entries:
                        writer.add_file(entry.name, entry.path)
                        done += entry.size
                        self.advance(done, total)
        except OSError:
            raise StageError('Falha ao gravar o backup. Confira o disco de destino e o espaço.') from None
        s.result = target
        self.carry_application()
        if s.missing:
            self.warn(f'Backup PARCIAL: {len(s.missing)} parte(s) ficaram fora.')
        self.warn(NOT_INCLUDED)
        if s.scope == 'full':
            self.warn(AGY_NOTE)

    def advance(self, done, total):
        if self.s.progress:
            self.s.progress(min(99, done * 100 // max(total, 1)))

    def carry_application(self):
        """Leva o próprio executável junto do backup: no Windows recém-formatado não há nada instalado."""
        if not getattr(sys, 'frozen', False):
            return
        target = self.s.backup / 'TimeDeFora-Backup.exe'
        if target.resolve() == Path(sys.executable).resolve():
            return
        try:
            shutil.copy2(sys.executable, target)
        except OSError:
            self.warn('Copie o TimeDeFora-Backup.exe para junto do backup: a cópia automática falhou.')

    def steps(self):
        if self.s.mode == 'save':
            return [('Conferir pastas e modo', self.preflight), ('Salvar e conferir integridade', self.save)]
        plan_steps = [('Conferir credencial de início', self.require_startup_credential),
                      ('Conferir backup e senha', self.preflight), ('Restaurar arquivos', self.restore),
                      ('Recriar segredos para este usuário', self.secrets), ('Ajustar caminhos', self.paths),
                      ('Instalar ferramentas', self.tools), ('Preparar código do Time de Fora', self.clone),
                      ('Restaurar configuração do agente', self.repo_files),
                      ('Recriar logins PSN para este usuário', self.psn_logins),
                      ('Criar ambientes e conferir painel', self.environments),
                      ('Ajustar variáveis, PATH e Git', self.system_settings), ('Configurar energia', self.power),
                      ('Registrar início automático', self.startup), ('Liberar firewall', self.firewall)]
        if self.s.start_services:
            plan_steps.extend([('Iniciar sistema', self.start), ('Aguardar API responder', self.health)])
        plan_steps.append(('Conferir o sistema restaurado', self.check_system))
        return plan_steps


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
