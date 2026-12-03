# SPDX-License-Identifier: AGPL-3.0-only
"""Guardas do protótipo PS5: identidade explícita, sem fallback."""
import re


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
