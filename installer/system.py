"""Ajustes do Windows e conferência pós-restauração: versões, tarefas, firewall, ambiente."""
import os
import re
import subprocess
import urllib.request

TASK_PREFIX = 'Time de Fora'
MAIN_TASK = 'Time de Fora - Iniciar'
FIREWALL_RULE = 'Time de Fora - Python'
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


def responds(url):
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            return response.status == 200
    except (OSError, ValueError):
        return False


def report_text(checks, manual):
    lines = ['Conferência da restauração', '']
    lines += [f'[{"OK" if ok else "PENDENTE"}] {name}' + (f' — {detail}' if detail else '')
              for name, ok, detail in checks]
    return '\n'.join(lines) + '\n\nFazer à mão:\n' + manual + '\n'
