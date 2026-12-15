"""Leitor PS App opt-in, independente do preparo e do OAuth Remote Play.

Uso local: python -m consoleagent.presence_app link RECORD_ID [--clipboard]
           python -m consoleagent.presence_app remove RECORD_ID
Nenhuma credencial é aceita na linha de comando ou emitida em diagnósticos.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from contextvars import ContextVar
from contextlib import contextmanager
import getpass
import json
import logging
import math
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import warnings

import httpx

from consoleagent.presence import Presence, normalize_title
from remoteplay.psn.accounts import DEFAULT_PATH, shared_store
from remoteplay.psn.oauth import OAuthCredentialsRejected

APP_PATH = Path(__file__).resolve().parents[1] / 'data' / 'psn_app_accounts.json.dpapi'
AUTH = 'https://ca.account.sony.com/api/authz/v3/oauth/'
ACCOUNT = 'https://dms.api.playstation.com/api/v1/devices/accounts/me'
# A consulta de conta devolve só accountId/accountDevices; o Online ID vem do perfil.
PROFILE = 'https://m.np.playstation.com/api/userProfile/v1/internal/users/{}/profiles'
CLIENT_ID = '09515159-7237-4370-9b40-3806e67c0891'
REDIRECT = 'com.scee.psxandroid.scecompcall://redirect'
# Identificador público do aplicativo da referência; não é credencial do operador.
PUBLIC_BASIC = 'MDk1MTUxNTktNzIzNy00MzcwLTliNDAtMzgwNmU2N2MwODkxOnVjUGprYTV0bnRCMktxc1A='
MIN_INTERVAL = 3
BLOCK_SECONDS = 300
log = logging.getLogger(__name__)

# HTTPX INFO contém accountId na URL; httpcore DEBUG pode conter Cookie/Location.
# Filtra apenas chamadas deste módulo, no contexto atual, sem afetar Remote Play.
_private_request = ContextVar('psn_app_private_request', default=False)


class _PrivateFilter(logging.Filter):
    def filter(self, record):
        return not _private_request.get()


for _name in ('httpx', 'httpcore', 'httpcore.connection', 'httpcore.http11',
              'httpcore.http2', 'httpcore.proxy', 'httpcore.socks'):
    logging.getLogger(_name).addFilter(_PrivateFilter())


class _Failure(Exception):
    """Somente códigos locais fixos; nunca conteúdo de resposta/exceção de rede."""


class _Gate:
    def __init__(self):
        self.lock = threading.Lock()
        self.next_query = 0.0
        self.blocked_until = 0.0


_gates = {}
_gates_lock = threading.Lock()


def _field(obj, name, default=None):
    if not isinstance(obj, dict):
        raise _Failure('invalid_response')
    values = [v for k, v in obj.items() if k.casefold() == name.casefold()]
    if len(values) > 1:
        raise _Failure('invalid_response')
    return values[0] if values else default


def _parse(payload):
    basic = _field(payload, 'basicPresence')
    primary = _field(basic, 'primaryPlatformInfo')
    status = _field(primary, 'onlineStatus')
    if not isinstance(status, str) or status.lower() not in ('online', 'offline', 'away', 'busy'):
        raise _Failure('invalid_response')
    titles = _field(basic, 'gameTitleInfoList', [])
    if not isinstance(titles, list) or len(titles) > 1:
        raise _Failure('invalid_response')
    title_id = name = ''
    if titles:
        raw = _field(titles[0], 'npTitleId', '')
        name = _field(titles[0], 'titleName', '')
        if not isinstance(raw, str) or not isinstance(name, str):
            raise _Failure('invalid_response')
        title_id = normalize_title(raw)
        name = ''.join(c for c in name if c.isprintable())[:120]
    online = status.lower() != 'offline'
    availability = _field(basic, 'availability')
    if availability is not None and (not isinstance(availability, str) or
                                    availability.lower() in ('offline', 'unavailable')):
        title_id = name = ''
    if not online:
        title_id = name = ''
    return Presence(online, title_id, name, 'psn_app')


def _encoded_account(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not re.fullmatch(r'[0-9]{1,20}', str(value)):
        raise _Failure('invalid_account')
    number = int(value)
    if not 0 < number < 2**64:
        raise _Failure('invalid_account')
    return base64.b64encode(number.to_bytes(8, 'little')).decode('ascii')


def _decimal_account(value):
    try:
        raw = base64.b64decode(value, validate=True)
        if len(raw) != 8 or base64.b64encode(raw).decode('ascii') != value:
            raise ValueError()
        number = int.from_bytes(raw, 'little')
        if not number:
            raise ValueError()
        return str(number)
    except Exception:
        raise _Failure('invalid_account') from None


class AppClient:
    """Cliente autenticado compartilhado; credenciais permanecem no cofre local.

    Instâncias no mesmo processo compartilham intervalo e exclusão por arquivo/conta.
    O cofre compartilhado serializa a rotação do refresh entre threads/event loops.
    Uma trava de arquivo exclusiva também protege CLI/processos concorrentes.
    """

    def __init__(self, record_id, store=None, remote_store=None, *, transport=None,
                 clock=time.monotonic, sleep=time.sleep):
        self.record_id = record_id
        self._store = store
        self._remote_store = remote_store
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self.unavailable_reason = ''
        # Não abre DPAPI no construtor: falha local também deve resultar em None.
        key = (str(Path(store.path if store is not None else APP_PATH).resolve()), record_id)
        with _gates_lock:
            self._gate = _gates.setdefault(key, _Gate())

    @property
    def store(self):
        if self._store is None:
            self._store = shared_store(APP_PATH)
        return self._store

    def _remote_account(self):
        remote = self._remote_store if self._remote_store is not None else shared_store(DEFAULT_PATH)
        record = remote.get(self.record_id)
        if not record or record.get('status') != 'linked':
            raise _Failure('remote_unavailable')
        account = record.get('account_id')
        _decimal_account(account)
        return account

    @contextmanager
    def _vault_lock(self):
        # Não usa o arquivo DPAPI como trava: o cofre substitui esse arquivo
        # atomicamente. O arquivo auxiliar contém apenas um byte, sem identidade.
        path = Path(self._store.path if self._store is not None else APP_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_name(path.name + '.lock').open('a+b') as handle:
            handle.seek(0, 2)
            if handle.tell() == 0:
                handle.write(b'\0')
                handle.flush()
            handle.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise _Failure('vault_busy') from None
            try:
                yield
            finally:
                handle.seek(0)
                if os.name == 'nt':
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _fail(self, reason):
        self.unavailable_reason = reason
        log.info('presenca_app_indisponivel: %s', reason)

    async def _request(self, client, method, url, **kwargs):
        private = _private_request.set(True)
        try:
            response = await client.request(method, url, **kwargs)
            if response.status_code in (403, 429):
                delay = BLOCK_SECONDS
                retry = response.headers.get('Retry-After', '')
                if retry.isascii() and retry.isdigit() and len(retry) <= 9:
                    delay = max(delay, int(retry))
                self._gate.blocked_until = max(self._gate.blocked_until, self._clock() + delay)
            return response
        finally:
            _private_request.reset(private)

    def _client(self):
        return httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=8,
                                 transport=self._transport)

    @staticmethod
    def _json_object(response):
        if response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json':
            raise _Failure('invalid_response')
        try:
            data = response.json()
        except ValueError:
            raise _Failure('invalid_response') from None
        if not isinstance(data, dict):
            raise _Failure('invalid_response')
        return data

    async def _token(self, client, **grant):
        response = await self._request(client, 'POST', AUTH + 'token',
            headers={'Authorization': 'Basic ' + PUBLIC_BASIC},
            data={**grant, 'token_format': 'jwt', 'redirect_uri': REDIRECT})
        if response.status_code != 200:
            # Só invalid_grant/401 é recusa explícita; 403 é restrição temporária.
            rejected = response.status_code == 401
            if response.status_code == 400:
                try:
                    body = self._json_object(response)
                    rejected = body.get('error') == 'invalid_grant'
                except _Failure:
                    pass
            if rejected:
                raise OAuthCredentialsRejected('credentials_rejected')
            raise _Failure(f'http_{response.status_code}')
        data = self._json_object(response)
        access = data.get('access_token')
        refresh = data.get('refresh_token', grant.get('refresh_token', ''))
        expires = data.get('expires_in')
        if (not isinstance(access, str) or not re.fullmatch(r'[A-Za-z0-9._~+/=-]{1,16384}', access)
                or not isinstance(refresh, str) or not re.fullmatch(r'[A-Za-z0-9._~+/=-]{1,16384}', refresh)
                or type(expires) not in (int, float) or not math.isfinite(expires) or not 0 < expires <= 31536000):
            raise _Failure('invalid_token')
        return dict(access_token=access, refresh_token=refresh, expires_at=time.time() + expires)

    async def _authenticated(self, method, url, *, before_send=None, cloud=False, **kwargs):
        account = self._remote_account()
        record = self.store.get(self.record_id)
        if not record or record.get('account_id') != account:
            raise _Failure('not_linked')
        async with self._client() as client:
            async def renew(refresh):
                try:
                    return await self._token(client, grant_type='refresh_token', refresh_token=refresh)
                except Exception as error:
                    detail = error.args[0] if isinstance(error, _Failure) and error.args else None
                    safe = (detail if isinstance(detail, str) and
                            (re.fullmatch(r'http_[0-9]{3}', detail) or detail in ('invalid_response', 'invalid_token'))
                            else type(error).__name__)
                    # O cofre encapsula a exceção: registra o código seguro antes de perdê-lo.
                    log.warning('psapp_token_refresh_falhou motivo=%s', safe)
                    raise
            try:
                token = await self.store.access_token(self.record_id, renew)
            except Exception as error:
                log.warning('psapp_token_indisponivel tipo=%s', type(error).__name__)
                saved = self.store.get(self.record_id)
                raise _Failure('link_expired' if saved and saved.get('status') == 'expired'
                               else 'refresh_unavailable') from None
            # Confere o vínculo outra vez após eventual renovação; token nunca sai deste cliente.
            if self._remote_account() != account:
                raise _Failure('account_mismatch')
            if before_send is not None:
                before_send()
            headers = {'Authorization': 'Bearer ' + token}
            if cloud:
                headers.update(Accept='application/json', **{'User-Agent': 'RpNetHttpUtilImpl'})
            return await self._request(client, method, url,
                                       headers=headers, **kwargs)

    def cloud(self, method, resource, *, params=None, data=None, before_send=None):
        """Somente contratos cloud conhecidos; retorna status/JSON, nunca token/headers."""
        if (method, resource) not in {('GET', 'clients'), ('GET', 'commands'), ('POST', 'commands')}:
            raise _Failure('invalid_cloud_request')
        with self._gate.lock:
            if self._clock() < self._gate.blocked_until:
                raise _Failure('cooldown')
            try:
                with self._vault_lock():
                    response = asyncio.run(self._authenticated(method,
                        'https://web.np.playstation.com/api/cloudAssistedNavigation/v2/users/me/' + resource,
                        params=params, json=data, before_send=before_send, cloud=True))
                try:
                    body = response.json()
                except ValueError:
                    body = None
                return response.status_code, body
            except _Failure:
                raise
            except Exception:
                raise _Failure('local_or_transport_error') from None


class AppPresence(AppClient):
    """Leitor de presença com o mesmo cofre e cliente autenticado do lançador."""

    async def _read(self):
        account = self._remote_account()
        url = ('https://m.np.playstation.com/api/userProfile/v2/internal/users/'
               + _decimal_account(account) + '/basicPresences?type=primary'
               '&platforms=PS4,PS5,MOBILE_APP,PSPC&withOwnGameTitleInfo=true')
        response = await self._authenticated('GET', url)
        if response.status_code != 200:
            raise _Failure(f'http_{response.status_code}')
        return _parse(response.json())

    def read(self) -> Presence | None:
        with self._gate.lock:
            if self._clock() < self._gate.blocked_until:
                self._fail('cooldown')
                return None
            try:
                # Intervalo normal aguarda e busca dado fresco. Só restrição
                # explícita 403/429 devolve cooldown imediatamente, sem esperar.
                remaining = self._gate.next_query - self._clock()
                if remaining > 0:
                    self._sleep(remaining)
                with self._vault_lock():
                    result = asyncio.run(self._read())
                self.unavailable_reason = ''
                return result
            except _Failure as error:
                self._fail(str(error))
            except Exception:
                self._fail('local_or_transport_error')
            finally:
                self._gate.next_query = max(self._gate.next_query, self._clock() + MIN_INTERVAL)
        return None

    async def _identity(self, client, access_token, expected):
        """(conta codificada, Online ID) do token, somente se for a conta do console."""
        headers = {'Authorization': 'Bearer ' + access_token}
        response = await self._request(client, 'GET', ACCOUNT, headers=headers)
        if response.status_code != 200:
            raise _Failure(f'http_{response.status_code}')
        account = _encoded_account(_field(self._json_object(response), 'accountId'))
        # Confere a conta antes de consultar o perfil de quem quer que seja.
        if account != expected or self._remote_account() != expected:
            raise _Failure('account_mismatch')
        response = await self._request(client, 'GET', PROFILE.format(_decimal_account(account)),
                                       headers=headers)
        if response.status_code != 200:
            raise _Failure(f'profile_http_{response.status_code}')
        online = _field(self._json_object(response), 'onlineId')
        if not isinstance(online, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{2,15}', online):
            raise _Failure('invalid_identity')
        return account, online

    async def _link(self, npsso, confirm_identity=None, *, identify_only=False):
        expected = self._remote_account()
        if not isinstance(npsso, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,4096}', npsso):
            raise _Failure('invalid_npsso')
        async with self._client() as client:
            query = urlencode(dict(access_type='offline', client_id=CLIENT_ID, redirect_uri=REDIRECT,
                                   response_type='code', scope='psn:mobile.v2.core psn:clientapp'))
            response = await self._request(client, 'GET', AUTH + 'authorize?' + query,
                                           headers={'Cookie': 'npsso=' + npsso})
            target = urlsplit(response.headers.get('Location', ''))
            values = parse_qs(target.query)
            codes = values.get('code', [])
            if (response.status_code not in (302, 303, 307, 308) or
                    target.scheme != 'com.scee.psxandroid.scecompcall' or target.netloc != 'redirect'
                    or target.path not in ('', '/') or target.fragment or values.get('error')
                    or len(codes) != 1 or not re.fullmatch(r'[!-~]{1,4096}', codes[0])):
                raise _Failure('authorization_refused')
            tokens = await self._token(client, grant_type='authorization_code', code=codes[0])
            account, online = await self._identity(client, tokens['access_token'], expected)
            identity = {'account_id': _decimal_account(account), 'online_id': online}
            if identify_only:
                return identity, tokens
            if confirm_identity is None or confirm_identity(identity) is not True:
                raise _Failure('identity_confirmation_required')
            if self._remote_account() != expected:
                raise _Failure('account_mismatch')
            self.store.upsert(self.record_id, 'PS App', account_id=account, status='linked',
                              online_id=online, last_error='', **tokens)

    def link(self, npsso, *, confirm_identity=None) -> bool:
        with self._gate.lock:
            if self._clock() < self._gate.blocked_until:
                self._fail('cooldown')
                return False
            try:
                with self._vault_lock():
                    asyncio.run(self._link(npsso, confirm_identity))
                self.unavailable_reason = ''
                return True
            except _Failure as error:
                self._fail(str(error))
            except Exception:
                self._fail('link_unavailable')
        return False

    def remove(self):
        with self._gate.lock:
            try:
                with self._vault_lock():
                    self.store.delete(self.record_id)
                self.unavailable_reason = ''
                return True
            except Exception:
                self._fail('store_unavailable')
                return False


def _clipboard():
    import tkinter
    root = tkinter.Tk()
    root.withdraw()
    try:
        try:
            raw = root.clipboard_get().strip()
        finally:
            root.clipboard_clear()
            root.update()
    finally:
        root.destroy()
    if raw.startswith('{'):
        raw = json.loads(raw).get('npsso', '')
    return raw


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse padrão repetiria os argumentos (possivelmente credenciais).
        raise _Failure('invalid_arguments')


def main(argv=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument('command', choices=('link', 'remove'))
    parser.add_argument('record_id')
    parser.add_argument('--clipboard', action='store_true')
    try:
        args = parser.parse_args(argv)
    except _Failure:
        print('invalid_arguments')
        return 2
    try:
        presence = AppPresence(args.record_id)
        if args.command == 'remove':
            ok = presence.remove()
        else:
            if args.clipboard:
                npsso = _clipboard()
            else:
                with warnings.catch_warnings():
                    warnings.simplefilter('error', getpass.GetPassWarning)
                    npsso = getpass.getpass('NPSSO (entrada oculta): ')
            try:
                def confirm(identity):
                    return input('Confirme a identidade PlayStation '
                                 + identity['online_id'] + ' / ' + identity['account_id']
                                 + ' (digite SIM): ') == 'SIM'
                ok = presence.link(npsso, confirm_identity=confirm)
            finally:
                del npsso
        print('ok' if ok else presence.unavailable_reason)
        return 0 if ok else 1
    except (KeyboardInterrupt, EOFError):
        print('cancelled')
        return 130
    except Exception:
        print('local_error')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
