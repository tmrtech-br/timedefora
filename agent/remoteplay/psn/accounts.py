# SPDX-License-Identifier: AGPL-3.0-only
"""Encrypted PSN account store, scoped to this ConsoleAgent Windows account.

Only sanitized metadata leaves this module. The JSON payload is encrypted in its
entirety before it touches disk. Atomic replacement prevents interrupted writes.
"""
from __future__ import annotations

import asyncio
import base64
import glob
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Protocol

from .oauth import OAuthCredentialsRejected
from .secrets import DpapiKeyError, WindowsDpapi

MAGIC = b'LOCAPLAY-PSN-DPAPI-V1\n'
ASIDE = '.ilegivel-'
RELOGIN_MESSAGE = ('Os logins PSN salvos neste PC não abrem com o usuário atual do Windows. '
                   'Faça o login Sony novamente.')
log = logging.getLogger(__name__)


class Protector(Protocol):
    def encrypt(self, value: bytes) -> bytes: ...
    def decrypt(self, value: bytes) -> bytes: ...


class AccountError(ValueError):
    pass


class RefreshLock:
    """Trava por conta que funciona entre threads e laços asyncio diferentes.

    As rotas do agente rodam no laço do FastAPI e cada console PSN roda no seu próprio laço;
    um asyncio.Lock comum não pode ser compartilhado entre eles.
    """

    def __init__(self):
        self._lock = threading.Lock()

    async def __aenter__(self):
        while not self._lock.acquire(blocking=False):
            await asyncio.sleep(0.02)
        return self

    async def __aexit__(self, *_):
        self._lock.release()

    def locked(self) -> bool:
        return self._lock.locked()


class PsnAccountStore:
    def __init__(self, path: str | Path, protector: Protector | None = None):
        self.path = Path(path)
        self.protector = protector if protector is not None else WindowsDpapi()
        self._io_lock = threading.RLock()
        self._refresh_locks: dict[str, RefreshLock] = {}
        self._mtime: int | None = None
        self._items: dict[str, dict] = self._read()

    def _stat(self) -> int | None:
        try:
            return self.path.stat().st_mtime_ns
        except FileNotFoundError:
            return None

    def _sync(self) -> None:
        """Recarrega o cofre se outro processo (ex.: CLI do agente) gravou o arquivo depois da última leitura."""
        if self._stat() != self._mtime:
            self._items = self._read()

    def _read(self) -> dict[str, dict]:
        # _mtime só avança em leitura concluída: uma falha passageira é tentada de novo,
        # sem gravar por cima do arquivo a partir de uma cópia antiga em memória.
        mtime = self._stat()
        if mtime is None:
            self._mtime = None
            return {}
        try:
            raw = self.path.read_bytes()
        except OSError as e:
            raise AccountError('O cofre PSN está ocupado ou inacessível agora. Tente de novo.') from e
        if not raw.startswith(MAGIC):
            raise AccountError('Arquivo de contas PSN inválido ou não cifrado. Não foi carregado.')
        try:
            decrypted = self.protector.decrypt(base64.b64decode(raw[len(MAGIC):], validate=True))
            data = json.loads(decrypted)
        except DpapiKeyError:
            self._set_aside(mtime, raw)
            return {}
        except Exception as e:
            raise AccountError('Não foi possível abrir as contas PSN. Confira o usuário Windows/DPAPI.') from e
        if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, dict) for k, v in data.items()):
            raise AccountError('Formato do cofre PSN inválido.')
        self._mtime = mtime
        return data

    def _set_aside(self, mtime: int, raw: bytes) -> None:
        """Guarda o cofre comprovadamente ilegível com outro nome (nunca apaga) e segue vazio.

        Outro processo pode trocar o arquivo entre a checagem e o rename. Por isso os bytes movidos são
        conferidos depois: se não forem os lidos, era um cofre novo e ele volta ao lugar.
        """
        busy = AccountError('O cofre PSN está ocupado ou inacessível agora. Tente de novo.')
        aside = self.path.with_name(f'{self.path.name}{ASIDE}{time.time_ns()}')
        try:
            if self._stat() != mtime:
                raise OSError('cofre alterado durante a leitura')
            os.rename(self.path, aside)
            moved = aside.read_bytes()
        except OSError as e:
            raise busy from e
        if moved != raw:
            try:
                if not self.path.exists():
                    os.rename(aside, self.path)      # devolve o cofre novo; nada é perdido
            except OSError:
                pass                                 # fica preservado em *.ilegivel-*
            raise busy
        self._mtime = None
        log.warning('cofre_psn_ilegivel preservado=%s: faça o login Sony novamente', aside.name)

    def missing_message(self, default: str) -> str:
        """Mensagem para conta ausente: explica o novo login quando o cofre antigo foi posto de lado."""
        if self._items:      # já há login novo: ausência é conta nunca vinculada
            return default
        aside = self.path.parent.glob(glob.escape(self.path.name + ASIDE) + '*')
        return RELOGIN_MESSAGE if any(aside) else default

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(self._items, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
        encoded = MAGIC + base64.b64encode(self.protector.encrypt(raw))
        temp = self.path.with_name(f'{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
        try:
            with temp.open('wb') as f:
                f.write(encoded)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)
        self._mtime = self._stat()

    @staticmethod
    def public(record: dict) -> dict:
        return {k: record.get(k) for k in ('id', 'label', 'status', 'online_id', 'account_id',
                                             'expires_at', 'last_check_at', 'last_error')}

    def get(self, account_id: str) -> dict | None:
        with self._io_lock:
            self._sync()
            value = self._items.get(account_id)
            return dict(value) if value else None

    def public_get(self, account_id: str) -> dict | None:
        value = self.get(account_id)
        return self.public(value) if value else None

    def upsert(self, record_id: str, label: str, **updates) -> dict:
        if not record_id or not label or len(label) > 80:
            raise AccountError('Identificador/rótulo PSN inválido.')
        allowed = {'access_token', 'refresh_token', 'expires_at', 'online_id', 'account_id',
                   'status', 'last_check_at', 'last_error', 'vault_ref'}
        if set(updates) - allowed:
            raise AccountError('Campo não permitido no cofre PSN.')
        with self._io_lock:
            self._sync()
            record = dict(self._items.get(record_id, {'id': record_id, 'status': 'pending'}))
            record.update({'id': record_id, 'label': label, **updates})
            self._items[record_id] = record
            self._write()
            return self.public(record)

    def update(self, record_id: str, **updates) -> dict:
        record = self.get(record_id)
        if record is None:
            raise AccountError(self.missing_message('Conta PSN não encontrada no agente. Inicie o vínculo novamente.'))
        return self.upsert(record_id, record['label'], **updates)

    def delete(self, account_id: str) -> bool:
        with self._io_lock:
            self._sync()
            if account_id not in self._items:
                return False
            del self._items[account_id]
            self._write()
            self._refresh_locks.pop(account_id, None)
            return True

    def refresh_lock(self, account_id: str) -> RefreshLock:
        with self._io_lock:
            return self._refresh_locks.setdefault(account_id, RefreshLock())

    async def access_token(self, record_id: str, renew, skew_seconds: int = 120) -> str:
        """Return a valid token, calling `await renew(refresh_token)` just once per account.

        Separate accounts have separate locks; a Sony outage for A never locks B.
        `renew` must return credentials in the request_token() shape.
        """
        async with self.refresh_lock(record_id):
            record = self.get(record_id)
            if not record:
                raise AccountError(self.missing_message('Conta PSN indisponível; verifique a autenticação.'))
            if record.get('status') in ('disabled', 'expired', 'error'):
                raise AccountError('Conta PSN indisponível; verifique a autenticação.')
            token = record.get('access_token')
            expires = float(record.get('expires_at') or 0)
            if token and expires > time.time() + skew_seconds:
                return str(token)
            refresh = record.get('refresh_token')
            if not refresh:
                self.update(record_id, status='expired', last_error='Refresh token ausente.')
                raise AccountError('Refresh token ausente; refaça o login Sony.')
            try:
                new = await renew(str(refresh))
                if not new.get('access_token'):
                    raise ValueError('Token de acesso ausente')
            except OAuthCredentialsRejected as e:
                # Só a recusa explícita da Sony (invalid_grant/401) invalida o vínculo.
                self.update(record_id, status='expired', last_error='A Sony recusou a renovação; faça login novamente.')
                raise AccountError('A Sony recusou a renovação do login PSN; vincule a conta novamente.') from e
            except Exception as e:
                # Rede fora, timeout ou erro temporário da Sony: a conta continua vinculada.
                self.update(record_id, last_error='Renovação PSN falhou temporariamente; tente de novo.',
                            last_check_at=time.time())
                raise AccountError('Não foi possível renovar o login PSN agora (falha temporária). Tente de novo.') from e
            self.update(record_id, **new, status='linked', last_error='', last_check_at=time.time())
            return str(new['access_token'])

    def expire_if_needed(self, account_id: str) -> dict:
        with self._io_lock:
            self._sync()
            record = self._items.get(account_id)
            if record is None:
                raise AccountError(self.missing_message('Conta PSN não encontrada.'))
            if record.get('expires_at') and float(record['expires_at']) <= time.time() and not record.get('refresh_token'):
                return self.update(account_id, status='expired', last_error='Token expirado. Vincule a conta novamente.')
            return self.public(record)


_shared: dict[Path, PsnAccountStore] = {}
_shared_lock = threading.Lock()


def shared_store(path: str | Path) -> PsnAccountStore:
    """Uma instância por arquivo no processo: rotas e conexões PSN veem os mesmos tokens e travas."""
    key = Path(path).resolve()
    with _shared_lock:
        store = _shared.get(key)
        if store is None:
            store = _shared[key] = PsnAccountStore(key)
        return store


DEFAULT_PATH = Path(__file__).resolve().parents[2] / 'data' / 'psn_accounts.json.dpapi'
