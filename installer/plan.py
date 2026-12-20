"""O que entra em cada modo de backup. Sistema = Time de Fora; Full = Sistema + Orca."""
from dataclasses import dataclass
from fnmatch import fnmatch
import os
from pathlib import Path

from installer.files import reject_links

SCOPES = ('sistema', 'full')
TRANSIENT = ('*.log', '*.lock', '*.tmp', '*.partial')
SECRET_FILES = ('*.dpapi', '*.dpapi.tmp', '*.dpapi.ilegivel-*', '*.tdfbackup')
TEST_ENV_SKIP_DIRS = (
    'venv', '.venv', '*-venv', 'python', 'pgsql', 'pgdata', 'pgdata-*', '.pgdata*',
    'runs', 'tmp', 'temp', 'logs', 'node_modules', '__pycache__', '.pytest_cache', '_download',
)
TEST_ENV_SKIP_FILES = TRANSIENT + SECRET_FILES + ('*.sqlite', '*.db', '*.zip', '*.msi', '*.exe')
ORCA_CACHE = ('Cache', 'Code Cache', 'GPUCache', 'DawnGraphiteCache', 'DawnWebGPUCache',
              'ShaderCache', 'GrShaderCache', 'Crashpad', 'logs')
TEAM_FOLDERS = ('_orchestrator', 'planos', 'prompts', 'regressivo', 'bancada', 'diagnosticos',
                'anexos-cards', 'auditoria_chatgpt', 'local', 'relatorios', '_LocaPlay_Backups', 'Portatil')


@dataclass(frozen=True)
class Item:
    key: str                  # prefixo dentro do backup
    label: str                # texto mostrado ao usuário
    scope: str                # 'sistema' entra nos dois modos; 'full' só no Full
    base: str                 # atributo de Settings
    path: str = ''            # caminho relativo à base
    skip_dirs: tuple = ()
    skip_files: tuple = ()
    only: tuple = ()          # se preenchido, só estes nomes no primeiro nível
    late: bool = False        # restaurar depois de clonar o código
    optional: bool = False    # pode legitimamente não existir: não torna o backup parcial

    def root(self, settings):
        return getattr(settings, self.base) / self.path


ITEMS = (
    Item('tdf', 'Sistema local, avatares e configurações', 'sistema', 'tdf',
         skip_dirs=('agent-venv', 'api-venv', 'logs', '__pycache__', 'supervisor-state', 'diag'),
         skip_files=TRANSIENT + SECRET_FILES),
    Item('tdf-test', 'Ambiente de teste local (scripts, config e dependências)', 'sistema', 'test_env',
         skip_dirs=TEST_ENV_SKIP_DIRS, skip_files=TEST_ENV_SKIP_FILES, optional=True),
    Item('agent', 'Configuração do agente (consoles)', 'sistema', 'repo', 'agent',
         only=('config.json',), late=True),
    Item('agent-data', 'Dados do agente (perfis de Remote Play)', 'sistema', 'repo', 'agent/data',
         skip_dirs=('__pycache__',), skip_files=TRANSIENT + SECRET_FILES + ('*.ilegivel-*',), late=True),
    Item('backend', 'Ambiente da API (.env)', 'sistema', 'repo', 'backend', only=('.env',), late=True),
    Item('ssh', 'Chaves SSH', 'sistema', 'user', '.ssh'),
    Item('config', 'Configurações de ferramentas (.config)', 'sistema', 'user', '.config',
         skip_dirs=('Cache', 'cache', 'orca', 'node_modules')),
    # O túnel usa token (.dpapi); a pasta só existe em instalações com túnel local.
    Item('cloudflared', 'Túnel Cloudflare', 'sistema', 'user', '.cloudflared', skip_files=TRANSIENT,
         optional=True),
    Item('git', 'Configuração do Git', 'sistema', 'user', only=('.gitconfig',)),
    Item('orca-roaming', 'Orca: bots, memórias e perfis', 'full', 'roaming', 'orca',
         skip_dirs=ORCA_CACHE, skip_files=TRANSIENT),
    Item('dot-orca', 'Orca: dados do usuário', 'full', 'user', '.orca', skip_files=TRANSIENT),
    Item('claude', 'Perfil Claude', 'full', 'user', '.claude',
         skip_dirs=('cache', 'paste-cache', 'shell-snapshots', 'telemetry', '.staging'), skip_files=TRANSIENT),
    Item('claude-json', 'Sessão Claude', 'full', 'user', only=('.claude.json*',)),
    Item('codex', 'Perfil Codex', 'full', 'user', '.codex',
         skip_dirs=('cache', 'log', 'logs', 'tmp', '.tmp'), skip_files=TRANSIENT),
    Item('gemini', 'Perfil AGY/Gemini', 'full', 'user', '.gemini',
         skip_dirs=('cache', 'tmp'), skip_files=TRANSIENT),
    *(Item(f'raiz/{name}', f'Equipe: {name}', 'full', 'root', name,
           skip_dirs=('locks', 'node_modules', '.venv', 'venv', '*-venv', 'pgdata', 'pgdata-*', '.pgdata*', '__pycache__'),
           skip_files=('*.tmp', '*.partial'))
      for name in TEAM_FOLDERS),
    Item('raiz-arquivos', 'Equipe: scripts avulsos', 'full', 'root', only=('limpar-para-backup.ps1',),
         optional=True),
)


@dataclass
class Entry:
    item: Item
    name: str                 # caminho dentro do backup
    path: Path
    size: int


def items_for(scope):
    if scope not in SCOPES:
        raise ValueError('Modo de backup desconhecido.')
    return [item for item in ITEMS if scope == 'full' or item.scope == 'sistema']


def _matches(name, patterns):
    return any(fnmatch(name.lower(), pattern.lower()) for pattern in patterns)


def is_link(path):
    """Symlink ou junction: nunca seguidos."""
    return path.is_symlink() or bool(getattr(path.lstat(), 'st_file_attributes', 0) & 1024)


def long_path(path):
    """Prefixo \\\\?\\ : um Windows recém-formatado ainda limita caminhos a 260 caracteres."""
    text = os.path.abspath(path)
    if os.name != 'nt' or text.startswith('\\\\'):
        return Path(text)
    return Path('\\\\?\\' + text)


def _walk(item, root):
    pending = [root]
    while pending:
        folder = pending.pop()
        for path in sorted(folder.iterdir()):
            top = folder == root
            if item.only and not (top and _matches(path.name, item.only)):
                continue
            if is_link(path):
                yield path, True
            elif path.is_dir():
                if not item.only and not _matches(path.name, item.skip_dirs):
                    pending.append(path)
            elif not _matches(path.name, item.skip_files):
                yield path, False


def collect(settings):
    """Arquivos do modo escolhido e a lista de links ignorados (não são seguidos)."""
    entries, links = [], []
    for item in items_for(settings.scope):
        root = item.root(settings)
        if not root.is_dir():
            continue
        reject_links(root)
        root = long_path(root)
        for path, linked in _walk(item, root):
            name = f'{item.key}/{path.relative_to(root).as_posix()}'
            if linked:
                links.append(name)
            else:
                entries.append(Entry(item, name, path, path.stat().st_size))
    return entries, links


def missing(scope, entries):
    """Partes esperadas no modo que não renderam nenhum arquivo."""
    found = {entry.item.key for entry in entries}
    result = [f'{item.label}: nada encontrado' for item in items_for(scope)
              if not item.optional and item.key not in found]
    if not any(entry.name.startswith('tdf/media/') for entry in entries):
        result.append('Avatares e mídia: nada encontrado')
    return result


def summary(entries):
    """[(rótulo, quantidade, bytes)] para mostrar antes de salvar."""
    totals = {}
    for entry in entries:
        count, size = totals.get(entry.item.label, (0, 0))
        totals[entry.item.label] = count + 1, size + entry.size
    return [(label, count, size) for label, (count, size) in totals.items()]


def item_of(name):
    """Item dono de um nome vindo do backup (chave mais longa primeiro)."""
    for item in ITEMS:
        if name.startswith(item.key + '/'):
            return item, name[len(item.key) + 1:]
    return None, None


def is_remote(path):
    """Destino em rede (UNC ou unidade mapeada). Backup é somente local."""
    text = str(path)
    if text.startswith(('\\\\', '//')):
        return True
    if os.name != 'nt':
        return False
    import ctypes
    return ctypes.windll.kernel32.GetDriveTypeW(os.path.splitdrive(text)[0] + '\\') == 4
