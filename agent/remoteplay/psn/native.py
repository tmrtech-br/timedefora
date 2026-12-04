# SPDX-License-Identifier: AGPL-3.0-only
"""Guardas do protótipo PS5: identidade explícita, sem fallback."""
import re
from contextlib import asynccontextmanager
from uuid import UUID


def validate_backend_association(console_id, target, grant):
    """Contrato privado; o chamador HTTP autentica o backend e valida a concessão."""
    try:
        a = target['ps5_association']
        if (not isinstance(a, dict) or a['contract'] != 'ps5_psn_v1'
                or a['console_id'] != console_id or a['physical_device_id'] != target['physical_device_id']
                or a['psn_account_id'] != target['psn_account_id'] or not a['psn_account_id']
                or type(a['revision']) is not int or a['revision'] < 1
                or not isinstance(a['account_id'], str) or not a['account_id'].isascii()
                or not a['account_id'].isdecimal() or not 0 < int(a['account_id']) < 2**64
                or not isinstance(grant, dict) or grant['console_id'] != console_id
                or 'physical:'+a['physical_device_id'] not in grant['resources']):
            raise ValueError()
        for value in (a['selection_id'], a['physical_device_id'], console_id):
            UUID(value)
        return (normalize_duid(a['device_uid']), a['psn_account_id'], str(int(a['account_id'])),
                (a['selection_id'], a['revision']))
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError('Associação PS5 PSN inválida ou divergente.') from None


def normalize_duid(value):
    if not isinstance(value, str) or re.fullmatch(r'[0-9a-fA-F]{64}', value) is None:
        raise ValueError('DUID PS5 ausente ou inválido na autorização local.')
    return value.lower()


def validate_target(target):
    if (target.platform != 'PS5' or getattr(target, 'ps5_psn_authorized', False) is not True
            or not target.psn_account_id):
        raise ValueError('Destino PS5 PSN sem autorização local explícita.')
    return normalize_duid(target.psn_device_uid)


def require_device(devices, duid):
    uid = normalize_duid(duid)
    matches = [d for d in devices if d.get('duid', '').lower() == uid]
    if len(matches) != 1 or matches[0].get('platform') != 'PS5' or matches[0].get('remoteplay_enabled') is not True:
        raise ValueError('PS5 autorizado ausente da conta ou Uso Remoto desabilitado.')


@asynccontextmanager
async def open_authorized_connection(client, store, target, receiver, progress, *, enabled=False):
    if enabled is not True:
        raise ValueError('Protótipo PS5 PSN desabilitado na configuração local.')
    duid = validate_target(target)
    from consoleagent import identity
    from .connection import open_psn_connection, reserve_psn_identity
    from .oauth import request_token
    record = store.get(target.psn_account_id)
    if record is None or record.get('status') != 'linked':
        raise ValueError('Conta PSN local indisponível para a bancada.')
    account = identity.account_id(record.get('account_id'), encoded=True)
    if getattr(target, 'psn_expected_account', '') and account != target.psn_expected_account:
        raise ValueError('Conta PSN divergente da associação aprovada.')
    if identity.enabled(target) and account != identity.expected(target):
        identity.reject('conta do registro PSN divergente')
    with reserve_psn_identity(account, duid, record_id=target.psn_account_id):
        token = await store.access_token(target.psn_account_id,
                                         lambda refresh: request_token(client, refresh_token=refresh))
        async with open_psn_connection(client, token, receiver, progress, platform='PS5', duid=duid,
                                       enabled=True, expected_account=account, resolution='720p', fps=30,
                                       quality='medium', identity_target=target if identity.enabled(target) else None) as session:
            yield session
