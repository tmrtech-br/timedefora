"""Descoberta Cloud PS5 privada via PlayStation App (Card #337).

Nunca lê ps5_console_selections nem infere o DUID Cloud a partir do DUID Remote Play.
Opções são efêmeras (AES-GCM, TTL 300s) e vinculadas ao contexto do console,
titular, hardware físico, conta PSN, agente e revisão do vínculo PlayStation App.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from contextvars import ContextVar
import json
import logging
import re
import time

from ..core import endpoint_http, security
from ..core.db import one, tx
from ..core.errors import AppError, conflict, not_found
from .profile_policy import normalize_account

PS5_CLOUD_CAPABILITY = 'ps5_cloud_v1'
OPTION_TTL = 300
CLOUD_DUID_RE = re.compile(r'^[A-Za-z0-9_-]{1,256}$')
_INVALID = 'Seleção Cloud inválida ou vencida. Consulte os consoles novamente.'
_FAILURE = 'Não foi possível consultar os consoles PS5 no PlayStation App. Tente novamente.'
_PRIVATE_HTTP = ContextVar('ps5_cloud_discovery_private_http', default=False)
log = logging.getLogger(__name__)


@contextmanager
def _private_http():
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


def _agent_target(conn, agent_id):
    row = one(conn, '''select endpoint_url, outbound_token_enc, is_simulated
                       from console_agents where id=%s''', (agent_id,))
    if not row or row['is_simulated'] or not row['endpoint_url'] or not row['outbound_token_enc']:
        raise conflict('ps5_agent_unavailable', 'O agente autorizado não está disponível.')
    return row['endpoint_url'].rstrip('/'), security.decrypt(row['outbound_token_enc'])


@_private_http()
def _agent_request(target, suffix, method='POST', payload=None):
    url, token = target
    kwargs = {'agent': True, 'timeout': 40, 'headers': {'Authorization': f'Bearer {token}'}}
    if payload is not None:
        kwargs['json'] = payload
    response = endpoint_http.request(method, url + suffix, **kwargs)
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError()
    return data


def _context(conn, console_id, account_id, owner_user_id=None, *, lock=False, agent_id=None):
    c = one(conn, '''select c.id, c.owner_user_id, c.physical_device_id, p.code platform_code,
                    coalesce(c.owner_onboarding_agent_id, cfg.agent_id) agent_id,
                    c.owner_requested_psn_account_id requested_account, cfg.psn_account_id configured_account,
                    c.owner_approved_at, c.owner_review_status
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
        if owner_user_id is not None and str(agent_id) != str(c['agent_id']):
            raise not_found()
        if str(agent_id) != str(c['agent_id']):
            c = {**c, 'saved_agent_id': c['agent_id'], 'agent_id': agent_id}
    if not c['agent_id']:
        raise conflict('ps5_agent_required', 'O vínculo Cloud ficará disponível assim que o console tiver um agente vinculado.')
    if any(c[k] is not None and str(c[k]) != str(account_id)
           for k in ('requested_account', 'configured_account')):
        raise conflict('ps5_context_changed', _INVALID)
    if a['agent_id'] is None or str(a['agent_id']) != str(c['agent_id']):
        raise conflict('ps5_context_changed', 'A conta PSN precisa estar vinculada ao mesmo agente do console.')
    if a['status'] != 'linked' or not a['account_id'] or a['agent_action']:
        raise conflict('ps5_account_unavailable', 'Vincule e valide a conta PSN antes de consultar o PS5 Cloud.')
    link = one(conn, 'select * from psapp_links where psn_account_id=%s' + (' for share' if lock else ''), (account_id,))
    if not link or link['state'] != 'active' or link['cleanup_pending'] or not link['vault_ref']:
        raise conflict('psapp_link_required', 'Conclua o vínculo do PlayStation App nesta conta antes de consultar o PS5 Cloud.')
    try:
        if normalize_account(a['account_id']) != normalize_account(link['confirmed_account_id']):
            raise ValueError()
    except Exception:
        raise conflict('psapp_identity_mismatch', 'A conta PSN atual não corresponde ao vínculo do PlayStation App.') from None
    return c, a, link


def _binding(c, a, link):
    binding = {key: str(value) for key, value in {
        'console': c['id'],
        'owner': c['owner_user_id'],
        'account': a['id'],
        'physical': c['physical_device_id'],
        'sony': a['account_id'],
        'agent': c['agent_id'],
        'account_agent': a['agent_id'],
        'requested': c['requested_account'],
        'configured': c['configured_account'],
        'psapp_revision': link['revision'],
        'vault_ref': link['vault_ref'],
    }.items()}
    if 'saved_agent_id' in c:
        binding['saved_agent'] = str(c['saved_agent_id'])
    return binding


def _safe_name(name, account, clients):
    if not isinstance(name, str):
        return 'PS5'
    secrets = [str(account.get('account_id') or ''), str(account['id'])]
    secrets.extend(item.get('duid') for item in clients if isinstance(item, dict))
    if any(isinstance(s, str) and s and s.lower() in name.lower() for s in secrets):
        return 'PS5'
    if re.search(r'[0-9a-fA-F]{16,}', name) or re.search(r'[\x00-\x1f\x7f]', name):
        return 'PS5'
    cleaned = name.strip()[:80]
    return cleaned or 'PS5'


def _previous_hardware_hmac(conn, c, account_id) -> str | None:
    """Identifica vínculo anterior no MESMO hardware físico (recriação), nunca por código."""
    row = one(conn, '''select cloud_duid_hmac from ps5_cloud_bindings
                       where physical_device_id=%s and owner_user_id is not distinct from %s
                         and psn_account_id=%s and console_id<>%s
                       order by confirmed_at desc, id desc limit 1''',
              (c['physical_device_id'], c['owner_user_id'], account_id, c['id']))
    return row['cloud_duid_hmac'] if row else None


def _friendly_reason(reason: str | None) -> str:
    return {
        'link_expired': 'O vínculo do PlayStation App expirou. Refaça o vínculo da conta e tente novamente.',
        'link_changed': 'O vínculo do PlayStation App mudou no agente. Recarregue e tente novamente.',
        'cooldown': 'A PlayStation pediu uma pausa temporária nas consultas. Aguarde alguns minutos e tente novamente.',
        'sony_unavailable': 'A PlayStation não respondeu à consulta Cloud. Tente novamente em instantes.',
    }.get(reason or '', _FAILURE)


def discover_cloud_options(console_id, account_id, *, owner_user_id=None, agent_id=None):
    with tx() as conn:
        c, a, link = _context(conn, console_id, account_id, owner_user_id, agent_id=agent_id)
        binding = _binding(c, a, link)
        target = _agent_target(conn, c['agent_id'])
        vault_ref = str(link['vault_ref'])
    try:
        announcement = _agent_request(target, '/', 'GET')
    except Exception:
        raise AppError(502, 'ps5_cloud_agent_unavailable', 'Não foi possível falar com o ConsoleAgent.') from None
    capabilities = announcement.get('capabilities') if isinstance(announcement, dict) else None
    if not isinstance(capabilities, list) or PS5_CLOUD_CAPABILITY not in capabilities:
        raise conflict('ps5_cloud_agent_outdated', 'Atualize o ConsoleAgent para habilitar a consulta automática do PS5 Cloud.')
    try:
        response = _agent_request(target, f'/v1/psn/accounts/{a["id"]}/app-link/clients',
                                  'POST', {'vault_ref': vault_ref})
    except Exception:
        raise AppError(502, 'ps5_cloud_discovery_failed', _FAILURE) from None
    if response.get('result') != 'success' or not isinstance(response.get('clients'), list):
        raise AppError(502, 'ps5_cloud_discovery_failed', _friendly_reason(response.get('reason')))
    clients = response['clients']
    if len(clients) > 100 or any(not isinstance(item, dict) for item in clients):
        raise AppError(502, 'ps5_cloud_discovery_failed', _FAILURE)

    with tx() as conn:
        c2, a2, link2 = _context(conn, console_id, account_id, owner_user_id, lock=True, agent_id=agent_id)
        if _binding(c2, a2, link2) != binding:
            raise conflict('ps5_context_changed', _INVALID)
        previous_hmac = _previous_hardware_hmac(conn, c2, account_id)
        expires = int(time.time()) + OPTION_TTL
        sanitized = []
        for item in clients:
            duid = item.get('duid')
            valid = item.get('platform') == 'PS5' and isinstance(duid, str) and CLOUD_DUID_RE.fullmatch(duid) is not None
            name = _safe_name(item.get('name'), a2, clients)
            sanitized.append((item, duid, valid, name))
        name_counts: dict[str, int] = {}
        for _, _, valid, name in sanitized:
            if valid:
                key = name.casefold()
                name_counts[key] = name_counts.get(key, 0) + 1
        options = []
        for item, duid, valid, name in sanitized:
            duplicate = valid and name_counts.get(name.casefold(), 0) > 1
            previously_linked = bool(
                valid and previous_hmac
                and security.hmac_hex('ps5-cloud-device-v1', duid) == previous_hmac
            )
            option = {
                'name': name,
                'platform': 'PS5',
                'cloud_ready': bool(valid and item.get('cloud_ready', True)),
                'duplicate_name': duplicate,
                'previously_linked_on_hardware': previously_linked,
                'option_id': None,
            }
            if not valid:
                option['reason'] = 'Formato de console incompatível.'
            elif duplicate:
                option['reason'] = (
                    'Há mais de um PS5 com este mesmo nome na conta. '
                    'Renomeie o console no PS5 (Configurações › Sistema › Informações do sistema) e consulte novamente.'
                )
            else:
                option['option_id'] = security.encrypt(json.dumps({
                    'purpose': 'ps5-cloud-discovery-v1',
                    'binding': binding,
                    'expires': expires,
                    'cloud_duid': duid,
                    'display_name': name,
                    'previously_linked': previously_linked,
                }))
            options.append(option)
        return {
            'online_id': link2['confirmed_online_id'],
            'options': options,
        }


def resolve_cloud_option(option_id, console_id, account_id, *, owner_user_id=None, conn=None, agent_id=None):
    """Resolve apenas no servidor; não é endpoint. Revalide na Sony antes de persistir."""
    if conn is None:
        with tx() as current:
            return resolve_cloud_option(option_id, console_id, account_id,
                                        owner_user_id=owner_user_id, conn=current, agent_id=agent_id)
    c, a, link = _context(conn, console_id, account_id, owner_user_id, lock=True, agent_id=agent_id)
    try:
        if not isinstance(option_id, str) or len(option_id) > 8192:
            raise ValueError()
        raw = base64.b64decode(option_id.encode('ascii'), altchars=b'-_', validate=True)
        if base64.urlsafe_b64encode(raw).decode('ascii') != option_id:
            raise ValueError()
        payload = json.loads(security.decrypt(option_id))
        now = time.time()
        duid = payload['cloud_duid']
        if (payload['purpose'] != 'ps5-cloud-discovery-v1'
                or payload['binding'] != _binding(c, a, link)
                or not now < payload['expires'] <= now + OPTION_TTL
                or not isinstance(duid, str) or CLOUD_DUID_RE.fullmatch(duid) is None):
            raise ValueError()
    except Exception:
        raise conflict('ps5_cloud_option_invalid', _INVALID) from None
    name = payload.get('display_name')
    if not isinstance(name, str) or not name or len(name) > 80:
        name = 'PS5'
    return {
        'cloud_duid': payload['cloud_duid'],
        'display_name': name,
        'previously_linked': payload.get('previously_linked') is True,
    }
