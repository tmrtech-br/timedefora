"""Decisões puras do cadastro de identidade (sem banco ou transporte)."""
import re
import base64
import binascii
from datetime import datetime, timedelta, timezone

from ..core.errors import conflict, unprocessable


def normalize_account(value):
    try:
        if not isinstance(value, str) or not value:
            raise ValueError
        if re.fullmatch(r'[0-9]{1,20}', value):
            number = int(value)
        else:
            raw = base64.b64decode(value, validate=True)
            if len(raw) != 8 or base64.b64encode(raw).decode('ascii') != value:
                raise ValueError
            number = int.from_bytes(raw, 'little')
        if not 0 < number < 2**64:
            raise ValueError
    except (ValueError, TypeError, binascii.Error):
        raise unprocessable('invalid_profile_account', 'Conta Sony inválida. Refaça o vínculo PSN.')
    return str(number)


def validate_profile_name(value, field):
    name = value.strip() if isinstance(value, str) else ''
    if not name or len(name) > 80 or any(ord(ch) < 32 for ch in name):
        if field == 'psn_online_id':
            raise unprocessable('invalid_psn_online_id', 'Informe o Online ID na PSN (até 80 caracteres).')
        raise unprocessable('invalid_profile_name', 'Informe o nome exibido do perfil (até 80 caracteres).')
    return name


def validate_rejection_reason(value):
    reason = value.strip() if isinstance(value, str) else ''
    if not 10 <= len(reason) <= 1000 or any(ord(ch) < 32 and ch not in '\n\r\t' for ch in reason):
        raise unprocessable('invalid_profile_rejection_reason', 'Informe o motivo da recusa (10 a 1000 caracteres).')
    return reason


def psn_name_warning(psn, display):
    if psn and display and psn != display:
        return 'psn_online_id_mismatch'
    return None


def deadline(start):
    return start + timedelta(days=7)


def public_profile(row):
    keys = ('id', 'physical_device_id', 'version', 'display_name', 'psn_online_id', 'state', 'is_current',
            'proposed_at', 'approved_by', 'approved_at', 'verified_at',
            'rejection_reason', 'rejected_by', 'rejected_at',
            'name_unique_attested_by', 'name_unique_attested_at', 'name_unique_attested_version')
    result = {key: row.get(key) for key in keys}
    result['warning_code'] = psn_name_warning(row.get('psn_online_id'), row.get('display_name'))
    result['warning'] = ('O Online ID na PSN difere do nome exibido no console.'
                         if result['warning_code'] else None)
    return result


def requirement_enforced(row, moment):
    if not row.get('profile_requirement_enabled'):
        return False
    return bool(row.get('profile_first_enabled_at') or row.get('profile_deadline') is None
                or moment >= row['profile_deadline'])


def require_testable(row, moment=None):
    if not requirement_enforced(row, moment or datetime.now(timezone.utc)):
        return
    if not row.get('is_current') or row.get('version') != row['profile_version'] or row.get('state') not in (
            'aprovado_para_teste', 'verificado', 'habilitado'):
        raise conflict('profile_not_approved', 'O perfil atual precisa de aprovação para teste.')


def require_current_material(version, material):
    if version and (not material or material.get('profile_version') != version or
                    (not material.get('title_id') and not material.get('steps'))):
        raise conflict('stale_profile_material', 'Reconheça e teste o jogo novamente para o perfil atual.')
