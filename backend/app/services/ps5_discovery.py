"""Descoberta PS5 privada, compartilhada pelos cadastros admin e proprietário.

Não persiste seleção nem habilita cadastro/conexão. A etapa 3 deve chamar
resolve_option dentro de sua transação e revalidar inventário antes de aplicar.
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import contextmanager
from contextvars import ContextVar
import logging
from functools import lru_cache
import importlib.util
import json
from pathlib import Path
import re
import sys
import time

import httpx
from ..core import endpoint_http

from ..core import security
from ..core.db import one, tx
from ..core.errors import AppError, conflict, not_found
from .ps5_psn import PS5_PSN_CAPABILITY, require_ps5_psn
from . import psn_oauth

OPTION_TTL = 300
_CONTRACT = {'capabilities': [PS5_PSN_CAPABILITY]}
_INVALID = 'Seleção inválida ou vencida. Consulte os consoles novamente.'
_FAILURE = 'Não foi possível consultar os consoles. Renove o login e tente novamente.'


_PRIVATE_HTTP = ContextVar('ps5_discovery_private_http', default=False)


@contextmanager
def _private_http():
    # HTTPX logs URLs at INFO; httpcore can log headers at DEBUG.
    # Filter only this context, preserving concurrent unrelated requests.
    class PrivateFilter(logging.Filter):
        def filter(self, record):
            return not _PRIVATE_HTTP.get()

    names = ('httpx', 'httpcore.connection', 'httpcore.http11', 'httpcore.http2',
             'httpcore.proxy', 'httpcore.http_proxy', 'httpcore.socks')
    loggers = [logging.getLogger(name) for name in names]
    guard = PrivateFilter()
    for logger in loggers:
        logger.addFilter(guard)
    token = _PRIVATE_HTTP.set(True)
    try:
        yield
    finally:
        _PRIVATE_HTTP.reset(token)
        for logger in loggers:
            logger.removeFilter(guard)


class _RefreshedDiscoveryFailure(Exception):
    """Keep rotated credentials encrypted even when the following query fails."""
    def __init__(self, credentials_enc):
        super().__init__(_FAILURE)
        self.credentials_enc = credentials_enc


@lru_cache(maxsize=1)
def _device_contract():
    # O módulo puro já distribuído no repositório é a autoridade do parser e da
    # paginação. Carregar por caminho também funciona com uvicorn a partir de backend/,
    # sem importar o runtime do agente ou alterar sys.path da API.
    path = Path(__file__).resolve().parents[3] / 'agent' / 'remoteplay' / 'psn' / 'devices.py'
    name = '_locaplay_psn_device_contract'
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses consulta o namespace do módulo
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(name, None)
        raise AppError(503, 'ps5_discovery_unavailable', _FAILURE) from None
    return module


def _context(conn, console_id, account_id, owner_user_id=None, *, lock=False, agent_id=None):
    c = one(conn, '''select c.id, c.owner_user_id, c.physical_device_id, p.code platform_code,
                    coalesce(c.owner_onboarding_agent_id, cfg.agent_id) agent_id,
                    c.owner_requested_psn_account_id requested_account, cfg.psn_account_id configured_account
                    from consoles c join platforms p on p.id=c.platform_id
                    join console_connection_configs cfg on cfg.console_id=c.id
                    where c.id=%s and c.deleted_at is null''' + (' for update of c, cfg' if lock else ''), (console_id,))
    a = one(conn, 'select * from psn_accounts where id=%s' + (' for update' if lock else ''), (account_id,))
    if (not c or not a or str(c['id']) != str(console_id) or str(a['id']) != str(account_id)
            or (owner_user_id is not None and str(c['owner_user_id']) != str(owner_user_id))
            or str(a['owner_user_id']) != str(c['owner_user_id'])):
        raise not_found()
    if c['platform_code'] != 'PS5':
        raise conflict('ps5_required', 'Selecione um console PS5.')
    if agent_id is not None:
        # Proprietários só consultam o agente já autorizado no cadastro.
        if owner_user_id is not None and str(agent_id) != str(c['agent_id']):
            raise not_found()
        if str(agent_id) != str(c['agent_id']):
            c = {**c, 'saved_agent_id': c['agent_id'], 'agent_id': agent_id}
    if any(c[k] is not None and str(c[k]) != str(account_id)
           for k in ('requested_account', 'configured_account')):
        raise conflict('ps5_context_changed', _INVALID)
    if a['agent_id'] is not None and str(a['agent_id']) != str(c['agent_id']):
        raise conflict('ps5_context_changed', 'A conta PSN não pertence ao agente selecionado. Confira a conta e o agente.')
    if a['status'] != 'linked' or not a['account_id'] or a['agent_action']:
        raise conflict('ps5_account_unavailable', 'Vincule e valide a conta antes de consultar os consoles.')
    return c, a


def _binding(c, a):
    # Identidades só existem dentro do envelope AES-GCM autenticado. A revisão
    # também invalida opções após novo login/troca de credenciais/agente.
    binding = {key: str(value) for key, value in {
        'console': c['id'], 'owner': c['owner_user_id'], 'account': a['id'],
        'physical': c['physical_device_id'],
        'sony': a['account_id'], 'agent': c['agent_id'], 'account_agent': a['agent_id'],
        'requested': c['requested_account'], 'configured': c['configured_account'],
        'revision': a.get('updated_at'),
        'credentials': security.sha256(a.get('credentials_enc') or ''),
    }.items()}
    if 'saved_agent_id' in c:
        binding['saved_agent'] = str(c['saved_agent_id'])
    return binding


def _agent_target(conn, agent_id):
    a = one(conn, '''select endpoint_url, outbound_token_enc, is_simulated
                     from console_agents where id=%s''', (agent_id,))
    if not a or a['is_simulated'] or not a['endpoint_url'] or not a['outbound_token_enc']:
        raise conflict('ps5_agent_unavailable', 'O agente autorizado não está disponível.')
    return a['endpoint_url'].rstrip('/'), security.decrypt(a['outbound_token_enc'])


@_private_http()
def _agent_request(target, suffix, method='POST'):
    url, token = target
    # Nunca propagar mensagens, códigos, corpos HTTP ou exceções do agente.
    response = endpoint_http.request(method, url + suffix, agent=True, timeout=40,
                                     headers={'Authorization': f'Bearer {token}'})
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError()
    return data


@_private_http()
def _server_devices(credentials):
    saved = json.loads(security.decrypt(credentials))

    async def query():
        async with httpx.AsyncClient(follow_redirects=False) as client:
            return await _device_contract().list_psn_devices(client, saved['access_token'])

    refreshed = None
    if not saved.get('access_token') or float(saved.get('expires_at') or 0) < time.time() + 120:
        # Renovação no servidor, sem transferência/importação para o agente.
        with httpx.Client(follow_redirects=False) as client:
            refreshed = psn_oauth.request_token(client, refresh_token=saved.get('refresh_token') or '')
        saved.update(refreshed)
    encrypted = security.encrypt(json.dumps(saved)) if refreshed else None
    try:
        devices = asyncio.run(query())
    except Exception:
        if encrypted:
            raise _RefreshedDiscoveryFailure(encrypted) from None
        raise AppError(502, 'ps5_discovery_failed', _FAILURE) from None
    return devices, encrypted


def _safe_name(name, account, devices):
    # Nome é entrada externa: nem um nome malicioso pode ecoar identificadores.
    if not isinstance(name, str):
        return 'PS5'
    secrets = [str(account.get('account_id') or ''), str(account['id'])]
    secrets.extend(d.get('duid') for d in devices if isinstance(d, dict))
    try:
        saved = json.loads(security.decrypt(account['credentials_enc'])) if account.get('credentials_enc') else {}
        secrets.extend(saved.get(k) for k in ('access_token', 'refresh_token', 'account_id'))
    except Exception:
        return 'PS5'
    if any(isinstance(s, str) and s and s.lower() in name.lower() for s in secrets):
        return 'PS5'
    if re.search(r'[0-9a-fA-F]{16,}', name) or re.search(r'[\x00-\x1f\x7f]', name):
        return 'PS5'
    cleaned = name.strip()[:80]
    return cleaned or 'PS5'


def discover(console_id, account_id, *, owner_user_id=None, agent_id=None):
    with tx() as conn:
        c, a = _context(conn, console_id, account_id, owner_user_id, agent_id=agent_id)
        # Local contract before any HTTP: disabled always refuses without Sony.
        require_ps5_psn(conn, _CONTRACT)
        binding = _binding(c, a)
        target = _agent_target(conn, c['agent_id']) if c['agent_id'] is not None else None
        if not a.get('credentials_enc') and (target is None or a['agent_id'] is None):
            raise conflict('ps5_login_required', 'Faça o login Sony antes de consultar os consoles.')
    try:
        announcement = _agent_request(target, '/', 'GET') if target else _CONTRACT
    except Exception:
        raise AppError(502, 'ps5_discovery_failed', _FAILURE) from None
    with tx() as conn:
        require_ps5_psn(conn, announcement)
        current = _context(conn, console_id, account_id, owner_user_id, agent_id=agent_id)
        if _binding(*current) != binding:
            raise conflict('ps5_context_changed', _INVALID)
    failed = False
    try:
        refreshed = None
        if a.get('credentials_enc'):
            devices, refreshed = _server_devices(a['credentials_enc'])
        else:
            devices = _agent_request(target, f'/v1/psn/accounts/{a["id"]}/devices')['devices']
        if not isinstance(devices, list) or len(devices) > 30 or any(not isinstance(d, dict) for d in devices):
            raise ValueError()
    except _RefreshedDiscoveryFailure as error:
        devices, refreshed, failed = [], error.credentials_enc, True
    except Exception:
        raise AppError(502, 'ps5_discovery_failed', _FAILURE) from None
    with tx() as conn:
        require_ps5_psn(conn, announcement)
        c2, a2 = _context(conn, console_id, account_id, owner_user_id, lock=True, agent_id=agent_id)
        if _binding(c2, a2) != binding:
            raise conflict('ps5_context_changed', _INVALID)
        if refreshed:
            # CAS: a transferência/novo login concorrente nunca é sobrescrito.
            row = one(conn, '''update psn_accounts set credentials_enc=%s
                               where id=%s and credentials_enc=%s returning *''',
                      (refreshed, account_id, a['credentials_enc']))
            if not row:
                raise conflict('ps5_context_changed', _INVALID)
            a = row
            binding = _binding(c2, a)
        expires = int(time.time()) + OPTION_TTL
        options = []
        for d in devices:
            duid = d.get('duid')
            valid = (d.get('platform') == 'PS5' and isinstance(duid, str)
                     and re.fullmatch(r'[0-9a-fA-F]{64}', duid) is not None)
            enabled = d.get('remoteplay_enabled') is True
            option = {'name': _safe_name(d.get('name'), a, devices), 'platform': 'PS5',
                      'remoteplay_enabled': enabled, 'option_id': None}
            if not valid:
                option['reason'] = 'Formato de console incompatível.'
            elif not enabled:
                option['reason'] = 'Uso Remoto desabilitado.'
            else:
                option['option_id'] = security.encrypt(json.dumps({
                    'purpose': 'ps5-discovery-v1', 'binding': binding, 'expires': expires,
                    'duid': duid.lower(), 'display_name': option['name']}))
            options.append(option)
    if failed:
        raise AppError(502, 'ps5_discovery_failed', _FAILURE) from None
    return {'options': options}


def resolve_option(option_id, console_id, account_id, *, owner_user_id=None, conn=None, details=False, agent_id=None):
    """Resolve apenas no servidor; não é endpoint. Não substitui reconsulta do inventário.

    A etapa 3 pode fornecer sua transação para persistir a associação atomicamente.
    A autorização por papel continua obrigatória no chamador.
    """
    if conn is None:
        with tx() as current:
            return resolve_option(option_id, console_id, account_id, owner_user_id=owner_user_id, conn=current, details=details, agent_id=agent_id)
    require_ps5_psn(conn, _CONTRACT)
    c, a = _context(conn, console_id, account_id, owner_user_id, lock=True, agent_id=agent_id)
    try:
        if not isinstance(option_id, str) or len(option_id) > 8192:
            raise ValueError()
        raw = base64.b64decode(option_id.encode('ascii'), altchars=b'-_', validate=True)
        if base64.urlsafe_b64encode(raw).decode('ascii') != option_id:
            raise ValueError()
        payload = json.loads(security.decrypt(option_id))
        now = time.time()
        if (payload['purpose'] != 'ps5-discovery-v1' or payload['binding'] != _binding(c, a)
                or not now < payload['expires'] <= now + OPTION_TTL
                or re.fullmatch(r'[0-9a-f]{64}', payload['duid']) is None):
            raise ValueError()
    except Exception:
        raise conflict('ps5_option_invalid', _INVALID) from None
    name = payload.get('display_name')
    if not isinstance(name, str) or not name or len(name) > 80:
        name = None  # Opções anteriores à 077 continuam válidas, sem inventar um nome.
    return {'duid': payload['duid'], 'display_name': name} if details else payload['duid']
