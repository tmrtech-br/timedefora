"""Ajustes do Windows e conferência pós-restauração: versões, tarefas, firewall, ambiente."""
import base64
import os
import re
import subprocess
import urllib.request
import ctypes
from ctypes import wintypes

TASK_PREFIX = 'Time de Fora'
MAIN_TASK = 'Time de Fora - Iniciar'
FIREWALL_RULE = 'Time de Fora - Python'
CHIAKI_REG_KEY = r'Software\Chiaki'
ALLOWED_REG_TYPES = frozenset({0, 1, 2, 3, 4, 7, 11})
MAX_REG_DEPTH = 16


def is_elevated():
    return os.name == 'nt' and bool(ctypes.windll.shell32.IsUserAnAdmin())


def validate_windows_password(password):
    """Valida conta atual e direito de logon em lote, sem criar tarefa ou iniciar processo."""
    security = ctypes.WinDLL('secur32', use_last_error=True)
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    size = wintypes.ULONG(1024)
    identity = ctypes.create_unicode_buffer(size.value)
    if not security.GetUserNameExW(2, identity, ctypes.byref(size)):
        return ctypes.get_last_error() or -1
    domain, separator, user = identity.value.partition('\\')
    if not separator or not user:
        return -1
    logon = advapi.LogonUserW
    logon.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                      wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    logon.restype = wintypes.BOOL
    token = wintypes.HANDLE()
    if not logon(user, domain, password, 4, 0, ctypes.byref(token)):
        return ctypes.get_last_error() or -1
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle(token)
    return 0
# Variáveis que o Windows recria sozinho: restaurar o valor antigo quebraria o perfil novo.
SKIP_ENV = {'path', 'temp', 'tmp', 'onedrive', 'onedriveconsumer'}


def capture(args, timeout=300):
    """Saída usada apenas internamente; nunca vai para a tela."""
    try:
        result = subprocess.run([str(a) for a in args], stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, errors='replace', timeout=timeout,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def normalize(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def pins(text):
    """{pacote: versão} das linhas `nome==versão` (freeze ou requirements)."""
    found = {}
    for line in text.splitlines():
        match = re.match(r'\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*([A-Za-z0-9.+!_-]+)', line)
        if match:
            found[normalize(match[1])] = match[2]
    return found


def freeze(python):
    """Freeze do venv só com `nome==versão` (URLs poderiam carregar credencial)."""
    output = capture([python, '-m', 'pip', 'freeze', '--disable-pip-version-check'])
    if output is None:
        return None
    return ''.join(f'{name}=={version}\n' for name, version in sorted(pins(output).items()))


def constraints(lock, requirements):
    """Lock do PC antigo sem o que o código atual já fixa: o código versionado manda."""
    fixed = set(pins(requirements)) | {'vgamepad'}
    return ''.join(f'{name}=={version}\n' for name, version in sorted(pins(lock).items()) if name not in fixed)


def differences(lock, installed):
    """Pacotes do lock ausentes ou em outra versão."""
    have = pins(installed)
    return [f'{name}: esperado {version}, instalado {have.get(name, "nenhum")}'
            for name, version in sorted(pins(lock).items()) if have.get(name) != version]


def task_names():
    output = capture(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                      f"Get-ScheduledTask -TaskName '{TASK_PREFIX}*' -ErrorAction SilentlyContinue "
                      '| ForEach-Object { $_.TaskName }'])
    return [line.strip() for line in (output or '').splitlines() if line.strip()]


def firewall_present():
    """Só vale a regra estreita: uma única, UDP, perfil Privado."""
    output = capture(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                      f"Get-NetFirewallRule -DisplayName '{FIREWALL_RULE}*' -ErrorAction SilentlyContinue "
                      "| Where-Object Enabled -eq 'True' | ForEach-Object { \"$($_.DisplayName)|$($_.Profile)\" }"])
    return (output or '').split('\n')[:-1] == [f'{FIREWALL_RULE} (UDP)|Private']


def base_python(venv_python):
    """O python.exe do venv só relança o interpretador base: a regra precisa apontar para ele."""
    output = capture([venv_python, '-c', 'import sys; print(sys._base_executable)'])
    return (output or '').strip() or None


def read_user_env():
    import winreg
    values = {}
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as key:
        for index in range(winreg.QueryInfoKey(key)[1]):
            name, value, kind = winreg.EnumValue(key, index)
            if isinstance(value, str):
                values[name] = [value, kind]
    return values


def write_user_env(name, value, kind):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment', 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, name, 0, kind, value)


def merge_env(saved, current, extra_paths=(), exists=os.path.isdir):
    """Só o que falta: variáveis ausentes e pastas do PATH que existem neste PC."""
    have = {name.lower(): name for name in current}
    changes = {name: value for name, value in saved.items()
               if name.lower() not in have and name.lower() not in SKIP_ENV}
    path_name = have.get('path', 'Path')
    value, kind = current.get(path_name, ['', 2])
    parts = [p for p in value.split(';') if p]
    known = {p.rstrip('\\').lower() for p in parts}
    old = next((v[0] for k, v in saved.items() if k.lower() == 'path'), '')
    for candidate in [*old.split(';'), *map(str, extra_paths)]:
        key = candidate.rstrip('\\').lower()
        if candidate and key not in known and exists(os.path.expandvars(candidate)):
            parts.append(candidate)
            known.add(key)
    joined = ';'.join(parts)
    if joined != value.rstrip(';'):
        changes[path_name] = [joined, kind]
    return changes


def _encode_reg_value(value, kind):
    kind = int(kind)
    if kind == 3 and value is None:
        value = b''
    if isinstance(value, (bytes, bytearray)):
        return {'type': kind, 'b64': base64.b64encode(bytes(value)).decode('ascii')}
    return {'type': kind, 'value': value}


def _decode_reg_value(entry):
    kind = entry['type']
    if 'b64' in entry:
        return base64.b64decode(entry['b64'], validate=True), kind
    return entry.get('value'), kind


def _validate_registry_tree(tree, depth=0):
    if not isinstance(tree, dict) or depth > MAX_REG_DEPTH:
        raise ValueError('Estrutura de registro inválida.')
    values = tree.get('values', {})
    subkeys = tree.get('subkeys', {})
    if not isinstance(values, dict) or not isinstance(subkeys, dict):
        raise ValueError('Estrutura de registro inválida.')
    for name, entry in values.items():
        if not isinstance(name, str) or '\x00' in name or not isinstance(entry, dict):
            raise ValueError('Valor de registro inválido.')
        kind = entry.get('type')
        if isinstance(kind, bool) or not isinstance(kind, int) or kind not in ALLOWED_REG_TYPES:
            raise ValueError('Tipo de registro inválido.')
        if kind in (0, 3):
            if 'b64' in entry:
                if not isinstance(entry['b64'], str):
                    raise ValueError('Valor binário de registro inválido.')
                base64.b64decode(entry['b64'], validate=True)
            elif entry.get('value') is not None:
                raise ValueError('Valor binário de registro inválido.')
        elif kind in (1, 2):
            if not isinstance(entry.get('value'), str):
                raise ValueError('Texto de registro inválido.')
        elif kind in (4, 11):
            val = entry.get('value')
            limit = 0xFFFFFFFF if kind == 4 else 0xFFFFFFFFFFFFFFFF
            if isinstance(val, bool) or not isinstance(val, int) or val < 0 or val > limit:
                raise ValueError('Inteiro de registro inválido.')
        elif kind == 7:
            val = entry.get('value')
            if not isinstance(val, list) or not all(isinstance(item, str) for item in val):
                raise ValueError('Lista de registro inválida.')
    for child, subtree in subkeys.items():
        if not isinstance(child, str) or not child or any(ch in child for ch in ('\\', '/', '\x00')):
            raise ValueError('Nome de subchave de registro inválido.')
        _validate_registry_tree(subtree, depth + 1)


def read_registry_tree(subkey, root=None, reg=None, _depth=0):
    """Lê recursivamente uma chave do registro em formato serializável em JSON; None se não existir."""
    if reg is None:
        import winreg as reg
    if root is None:
        root = reg.HKEY_CURRENT_USER
    if _depth > MAX_REG_DEPTH:
        return {'values': {}, 'subkeys': {}}
    try:
        key = reg.OpenKey(root, subkey)
    except FileNotFoundError:
        return None
    with key:
        subkey_count, value_count, _ = reg.QueryInfoKey(key)
        values = {}
        for index in range(value_count):
            name, value, kind = reg.EnumValue(key, index)
            if kind in ALLOWED_REG_TYPES:
                values[name] = _encode_reg_value(value, kind)
        subkeys = {}
        for index in range(subkey_count):
            child = reg.EnumKey(key, index)
            subtree = read_registry_tree(f'{subkey}\\{child}', root, reg, _depth + 1)
            if subtree is not None:
                subkeys[child] = subtree
    return {'values': values, 'subkeys': subkeys}


def _tree_has_data(tree):
    if not isinstance(tree, dict):
        return False
    if tree.get('values'):
        return True
    return any(_tree_has_data(sub) for sub in tree.get('subkeys', {}).values())


def write_registry_tree(subkey, tree, root=None, reg=None, overwrite=False, _depth=0):
    """Restaura uma árvore do registro.

    Com overwrite=False (padrão), não mescla valor a valor sobre uma chave já populada (o que
    quebraria listas indexadas do QSettings como registered_hosts/size): retorna False e mantém
    o registro existente intacto. Retorna True quando grava.
    """
    if _depth == 0:
        _validate_registry_tree(tree)
    if reg is None:
        import winreg as reg
    if root is None:
        root = reg.HKEY_CURRENT_USER
    if _depth == 0 and not overwrite:
        if _tree_has_data(read_registry_tree(subkey, root=root, reg=reg)):
            return False
    with reg.CreateKeyEx(root, subkey, 0, reg.KEY_READ | reg.KEY_SET_VALUE) as key:
        for name, entry in tree.get('values', {}).items():
            value, kind = _decode_reg_value(entry)
            reg.SetValueEx(key, name, 0, kind, value)
    for child, subtree in tree.get('subkeys', {}).items():
        write_registry_tree(f'{subkey}\\{child}', subtree, root, reg, True, _depth + 1)
    return True


def read_chiaki_reg():
    return read_registry_tree(CHIAKI_REG_KEY)


def write_chiaki_reg(tree, overwrite=False):
    return write_registry_tree(CHIAKI_REG_KEY, tree, overwrite=overwrite)


def chiaki_present():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CHIAKI_REG_KEY):
            return True
    except OSError:
        return False


def responds(url):
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            return response.status == 200
    except (OSError, ValueError):
        return False


def report_text(checks, manual, preserved_newer=()):
    lines = ['Conferência da restauração', '']
    lines += [f'[{"OK" if ok else "PENDENTE"}] {name}' + (f' — {detail}' if detail else '')
              for name, ok, detail in checks]
    if preserved_newer:
        lines += ['', f'Arquivos mais novos que o backup (mantidos neste PC: {len(preserved_newer)}):']
        lines += [f'- {name}' for name in preserved_newer]
    return '\n'.join(lines) + '\n\nFazer à mão:\n' + manual + '\n'
