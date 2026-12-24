"""Tentativas PS App: tokens derivados apenas em memória até confirmação visual."""
import asyncio
import logging
import threading
import time
from uuid import UUID

from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from .presence_app import AppPresence, APP_PATH, _Failure, _decimal_account
from remoteplay.psn.accounts import shared_store, PsnAccountStore

log = logging.getLogger(__name__)


class Identify(BaseModel):
    model_config = ConfigDict(extra='forbid')
    attempt_id: UUID
    npsso: SecretStr = Field(min_length=1, max_length=4096)


class Confirm(BaseModel):
    model_config = ConfigDict(extra='forbid')
    attempt_id: UUID
    account_id: str = Field(pattern=r'^[0-9]{1,20}$')
    online_id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_-]{2,15}$')
    identity_confirmed: StrictBool


class Remove(BaseModel):
    model_config = ConfigDict(extra='forbid')
    vault_ref: UUID


class Inventory(Remove):
    duid: str = Field(pattern=r'^[A-Za-z0-9_-]{1,256}$')


class Attempts:
    def __init__(self, factory, clock=time.monotonic):
        self.factory, self.clock = factory, clock
        self.pending = {}
        self.expirations = {}
        self.lock = threading.Lock()

    def _drop(self, key):
        timer = self.expirations.pop(key, None)
        if timer:
            timer.cancel()
        return self.pending.pop(key, None)

    def _expire(self, key, deadline):
        with self.lock:
            saved = self.pending.get(key)
            if saved and saved[0] == deadline:
                self._drop(key)

    def identify(self, record_id, attempt_id, npsso):
        app = self.factory(record_id)
        # Ordem ?nica: conta -> registro de tentativas -> cofre. Rede nunca
        # segura a trava global; revoga??o n?o ultrapassa uma confirma??o.
        with app._gate.lock:
            if app._clock() < app._gate.blocked_until:
                raise _Failure('cooldown')
            key = (record_id, str(attempt_id))
            with self.lock:
                for expired, saved in list(self.pending.items()):
                    if saved[0] <= self.clock():
                        self._drop(expired)
                self._drop(key)
                if len(self.pending) >= 128:
                    raise _Failure('busy')
                deadline = self.clock() + 120
                ticket = (deadline, None, None)
                self.pending[key] = ticket
                timer = threading.Timer(120, self._expire, args=(key, deadline))
                timer.daemon = True
                self.expirations[key] = timer
                timer.start()
            try:
                with app._vault_lock():
                    identity, tokens = asyncio.run(app._link(npsso, identify_only=True))
                with self.lock:
                    if self.pending.get(key) is not ticket or deadline <= self.clock():
                        raise _Failure('attempt_expired')
                    self.pending[key] = (deadline, identity, tokens)
                return identity
            except Exception:
                with self.lock:
                    self._drop(key)
                raise

    def confirm(self, record_id, body):
        app = self.factory(record_id)
        with app._gate.lock:
            with self.lock:
                saved = self._drop((record_id, str(body.attempt_id)))
            if not saved or saved[0] <= self.clock() or body.identity_confirmed is not True:
                raise _Failure('attempt_expired')
            identity, tokens = saved[1:]
            if identity != {'account_id': body.account_id, 'online_id': body.online_id}:
                raise _Failure('account_mismatch')
            async def verify():
                async with app._client() as client:
                    account, online = await app._identity(client, tokens['access_token'],
                                                          app._remote_account())
                    if _decimal_account(account) != body.account_id or online != body.online_id:
                        raise _Failure('account_mismatch')
                    return account
            with app._vault_lock():
                if app._clock() < app._gate.blocked_until:
                    raise _Failure('cooldown')
                account = asyncio.run(verify())
                if saved[0] <= self.clock():
                    raise _Failure('attempt_expired')
                previous = app.store.get(record_id)
                if previous:
                    # Vínculo antigo (feito pela CLI) não tem vault_ref: o fluxo novo o assume
                    # se for a mesma conta. Qualquer outro registro exige revogação antes.
                    ref = previous.get('vault_ref')
                    same = previous.get('account_id') == account if ref is None else ref == str(body.attempt_id)
                    if not same:
                        raise _Failure('revoke_required')
                app.store.upsert(record_id, 'PS App', account_id=account, online_id=body.online_id,
                                 status='linked', vault_ref=str(body.attempt_id), last_error='', **tokens)
            return {'ok': True, 'vault_ref': str(body.attempt_id), **identity}

    def remove(self, record_id, vault_ref):
        app = self.factory(record_id)
        with app._gate.lock:
            with self.lock:
                for key in list(self.pending):
                    if key[0] == record_id:
                        self._drop(key)
            with app._vault_lock():
                saved = app.store.get(record_id)
                if saved and saved.get('vault_ref') not in (None, str(vault_ref)):
                    raise _Failure('vault_revision')
                app.store.delete(record_id)
            return {'ok': True}

    def purge(self, record_id):
        """Card 513: conta excluída/sem console. Apaga qualquer revisão guardada desta conta."""
        app = self.factory(record_id)
        with app._gate.lock:
            with self.lock:
                for key in list(self.pending):
                    if key[0] == record_id:
                        self._drop(key)
            with app._vault_lock():
                app.store.delete(record_id)      # já ausente também é remoção concluída
            return {'ok': True, 'purged': True}


class PrivateRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        async def safe(request):
            try:
                return await handler(request)
            except RequestValidationError:
                return JSONResponse(status_code=422, content={'code': 'invalid_request',
                                    'message': 'Verifique os dados enviados.'})
        return safe


def register(router, authorize, remote_vault, path=None, protector=None):
    from fastapi import APIRouter
    parent = router
    router = APIRouter(route_class=PrivateRoute)
    def factory(record_id):
        store = (PsnAccountStore(path, protector=protector) if protector is not None
                 else shared_store(path or APP_PATH))
        return AppPresence(record_id, store=store, remote_store=remote_vault())
    attempts = Attempts(factory)

    def failed(stage, error):
        # Só códigos locais fixos ou o tipo da exceção: nunca mensagem da Sony, código ou token.
        reason = str(error) if isinstance(error, _Failure) else type(error).__name__
        log.warning('vinculo_ps_app_falhou etapa=%s motivo=%s', stage, reason)
        return JSONResponse(status_code=503, content={'code': 'psapp_unavailable',
                            'message': 'Vínculo PS App indisponível. Refaça a tentativa.'})

    @router.post('/{account_id}/app-link/clients')
    async def cloud_clients(account_id: UUID, body: Remove, request: Request):
        if failure := authorize(request):
            return failure
        def read():
            from .inventory import list_cloud_clients
            app = factory(str(account_id))
            with app._gate.lock:
                with app._vault_lock():
                    record = app.store.get(str(account_id))
                    if not record or record.get('vault_ref') != str(body.vault_ref):
                        log.warning('clientes_cloud_ps5_falhou motivo=link_changed')
                        return {'result': 'unavailable', 'clients': [], 'reason': 'link_changed'}
            result = list_cloud_clients(app)
            with app._gate.lock:
                with app._vault_lock():
                    record = app.store.get(str(account_id))
                    if not record or record.get('vault_ref') != str(body.vault_ref):
                        log.warning('clientes_cloud_ps5_falhou motivo=link_changed')
                        return {'result': 'unavailable', 'clients': [], 'reason': 'link_changed'}
            return result
        try:
            return await run_in_threadpool(read)
        except Exception as error:
            log.warning('clientes_cloud_ps5_falhou motivo=%s', type(error).__name__)
            return {'result': 'unavailable', 'clients': [], 'reason': 'agent_unavailable'}

    @router.post('/{account_id}/app-link/inventory')
    async def inventory(account_id: UUID, body: Inventory, request: Request):
        if failure := authorize(request):
            return failure
        def read():
            from .inventory import query_inventory
            app = factory(str(account_id))
            with app._gate.lock:
                with app._vault_lock():
                    record = app.store.get(str(account_id))
                    if not record or record.get('vault_ref') != str(body.vault_ref):
                        log.warning('inventario_ps5_falhou motivo=link_changed')
                        return {'result': 'unavailable', 'codes': [], 'reason': 'link_changed'}
            result = query_inventory(app, body.duid)
            with app._gate.lock:
                with app._vault_lock():
                    record = app.store.get(str(account_id))
                    if not record or record.get('vault_ref') != str(body.vault_ref):
                        log.warning('inventario_ps5_falhou motivo=link_changed')
                        return {'result': 'unavailable', 'codes': [], 'reason': 'link_changed'}
            return result
        try:
            return await run_in_threadpool(read)
        except Exception as error:
            log.warning('inventario_ps5_falhou motivo=%s', type(error).__name__)
            return {'result': 'unavailable', 'codes': [], 'reason': 'agent_unavailable'}

    @router.post('/{account_id}/app-link/identify')
    async def identify(account_id: UUID, body: Identify, request: Request):
        if failure := authorize(request):
            return failure
        try:
            return await run_in_threadpool(attempts.identify, str(account_id), body.attempt_id,
                                           body.npsso.get_secret_value())
        except Exception as error:
            return failed('identify', error)

    @router.post('/{account_id}/app-link/confirm')
    async def confirm(account_id: UUID, body: Confirm, request: Request):
        if failure := authorize(request):
            return failure
        try:
            return await run_in_threadpool(attempts.confirm, str(account_id), body)
        except Exception as error:
            return failed('confirm', error)

    @router.post('/{account_id}/app-link/purge')
    async def purge(account_id: UUID, request: Request):
        if failure := authorize(request):
            return failure
        try:
            return await run_in_threadpool(attempts.purge, str(account_id))
        except Exception as error:
            return failed('purge', error)

    @router.post('/{account_id}/app-link/revoke')
    async def remove(account_id: UUID, body: Remove, request: Request):
        if failure := authorize(request):
            return failure
        try:
            return await run_in_threadpool(attempts.remove, str(account_id), body.vault_ref)
        except Exception as error:
            return failed('revoke', error)
    parent.include_router(router)
