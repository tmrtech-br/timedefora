"""Histórico e registro locais do aplicativo. Só nomes de etapas, caminhos e resultados."""
import json
import os
from pathlib import Path
import time

LIMIT = 50


def folder():
    """Fora de Timedefora: restaurar ou salvar o sistema não mexe no histórico."""
    return Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'TimeDeForaBackup'


def load(base=None):
    try:
        data = json.loads(((base or folder()) / 'historico.json').read_text(encoding='utf-8'))
        return [item for item in data if isinstance(item, dict)][:LIMIT]
    except (OSError, ValueError, TypeError):
        return []


def add(operation, scope, path, ok, base=None, partial=False):
    base = base or folder()
    entry = {'when': time.strftime('%d/%m/%Y %H:%M'), 'operation': operation, 'scope': scope,
             'path': str(path), 'ok': bool(ok), 'partial': bool(partial)}
    try:
        base.mkdir(parents=True, exist_ok=True)
        temp = base / 'historico.json.tmp'
        temp.write_text(json.dumps([entry, *load(base)][:LIMIT], ensure_ascii=False), encoding='utf-8')
        temp.replace(base / 'historico.json')
    except OSError:
        pass      # histórico é conveniência: nunca derruba uma operação concluída


def log(line, base=None):
    base = base or folder()
    try:
        base.mkdir(parents=True, exist_ok=True)
        with (base / 'registro.log').open('a', encoding='utf-8') as stream:
            stream.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} {line}\n')
    except OSError:
        pass
