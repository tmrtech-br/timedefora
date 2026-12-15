"""Logins PSN do agente: levados dentro do cofre por senha e recifrados para o usuário novo.

O agente cifra cada arquivo inteiro com o DPAPI do usuário atual. Nada em claro toca o disco.
"""
import base64
import json
import os
import time

from installer.vault import DpapiKeyError, VaultError, dpapi

MAGIC = b'LOCAPLAY-PSN-DPAPI-V1\n'
# Nome no cofre -> arquivo em agent/data. O sufixo .dpapi mantém o formato TDFV1 já aceito.
FILES = {'psn-agent-accounts.dpapi': 'psn_accounts.json.dpapi',
         'psn-agent-app-accounts.dpapi': 'psn_app_accounts.json.dpapi'}


def data_dir(repo):
    return repo / 'agent' / 'data'


def _open(path):
    """Contas do arquivo; DpapiKeyError quando é comprovadamente de outro usuário."""
    raw = path.read_bytes()
    try:
        if not raw.startswith(MAGIC):
            raise ValueError
        accounts = json.loads(dpapi(base64.b64decode(raw[len(MAGIC):], validate=True), False))
        if not isinstance(accounts, dict):
            raise ValueError
    except DpapiKeyError:
        raise
    except ValueError:  # inclui VaultError; a mensagem original não é propagada
        raise VaultError('Não foi possível ler um cofre PSN do agente.') from None
    return accounts


def export(repo):
    """Retorna (entradas para o cofre, nomes dos arquivos que não abrem neste usuário)."""
    values, unreadable = {}, []
    for name, filename in FILES.items():
        path = data_dir(repo) / filename
        if not path.is_file():
            continue
        try:
            accounts = _open(path)
        except DpapiKeyError:
            unreadable.append(filename)
            continue
        if accounts:
            values[name] = json.dumps(accounts, ensure_ascii=False, separators=(',', ':'))
    return values, unreadable


def restore(repo, values):
    """Recria os arquivos para este usuário. O login que já abre aqui prevalece sobre o do backup."""
    for name, filename in FILES.items():
        if name not in values:
            continue
        accounts = json.loads(values[name])
        if not isinstance(accounts, dict):
            raise VaultError('Conteúdo do cofre inválido.')
        path = data_dir(repo) / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file():
            try:
                accounts = {**accounts, **_open(path)}
            except DpapiKeyError:
                # Arquivo copiado do PC antigo: preservado de lado, nunca apagado.
                os.rename(path, path.with_name(f'{filename}.ilegivel-{time.time_ns()}'))
        raw = json.dumps(accounts, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        temp = path.with_name(filename + '.restore.tmp')
        try:
            temp.write_bytes(MAGIC + base64.b64encode(dpapi(raw)))
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
