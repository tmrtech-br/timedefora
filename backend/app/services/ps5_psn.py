"""Portão PS5 PSN e associação privada aplicada para o transporte backend→agente.

Não substitui os portões de publicação, piloto, perfil ou prontidão operacional.
"""
from ..core.errors import AppError
from .settings_store import get_settings
from ..core.db import tx, one
from ..core import security
import re
import base64

# Versão no nome, como strict_pairing_v1 no anúncio GET / do agente.
# Alterações incompatíveis exigem nova versão; não inferir pelo release do agente.
PS5_PSN_CAPABILITY = 'ps5_psn_v1'


def require_ps5_psn(conn, agent_announcement: object) -> None:
    """Exige True literal e anúncio GET / com a versão exata do contrato.

    O chamador fornece o anúncio do agente selecionado, obtido pelo transporte
    autenticado existente. Ausência ou formato inválido são incompatíveis.
    Não consulta rede, não altera dados e não substitui as demais validações.
    """
    if get_settings(conn).get('ps5_psn_enabled') is not True:
        raise AppError(409, 'ps5_psn_disabled', 'O uso de PS5 pela PSN está desativado.')
    capabilities = agent_announcement.get('capabilities') if isinstance(agent_announcement, dict) else None
    if not isinstance(capabilities, list) or PS5_PSN_CAPABILITY not in capabilities:
        raise AppError(409, 'ps5_psn_agent_incompatible',
                       'O agente não é compatível com o contrato PS5 PSN exigido.')


def require_room_admission(conn, ref, session_id=None):
    """Reversão fecha novas entradas; somente sessão já admitida pode drenar."""
    if ref.platform_code != 'PS5' or ref.method != 'remote_play_native' or ref.settings.get('network_route') != 'internet_psn':
        return
    if get_settings(conn).get('ps5_psn_enabled') is True:
        return
    generation = ref.settings.get('central_exclusion_generation')
    if session_id and type(generation) is int and one(conn, '''select s.id from game_sessions s
        join reservations r on r.id=s.reservation_id join users u on u.id=s.user_id
        join operational_leases l on l.console_id=s.console_id and l.generation=%s
        where s.id=%s and s.console_id=%s and s.status='active' and s.first_connected_at is not null
          and s.profile_interrupted_at is null and s.contract_ends_at>clock_timestamp()
          and r.status='active' and r.ends_at>clock_timestamp()
          and u.status='active' and u.deleted_at is null
          and l.released_at is null and l.expires_at>clock_timestamp()''',
        (generation, session_id, ref.console_id)):
        return
    raise AppError(409, 'ps5_psn_disabled', 'O uso de PS5 pela PSN está desativado.')


def association_for_dispatch(ref, announcement, operation=None):
    """Resolve somente seleção aplicada, com conta/titular/físico atuais. Sem rede na transação."""
    with tx() as conn:
        if get_settings(conn).get('ps5_psn_enabled') is not True:
            if not operation or operation.get('action') not in ('stream/start', 'stream/webrtc', 'stream/status', 'input', 'metrics'):
                require_ps5_psn(conn, announcement)
            require_room_admission(conn, ref, (operation or {}).get('session_id'))
        else:
            require_ps5_psn(conn, announcement)
        capabilities = announcement.get('capabilities') if isinstance(announcement, dict) else None
        if not isinstance(capabilities, list) or PS5_PSN_CAPABILITY not in capabilities:
            raise AppError(409, 'ps5_psn_agent_incompatible', 'O agente não é compatível com o contrato PS5 PSN exigido.')
        row = one(conn, '''select s.*, a.account_id, cfg.version, cfg.agent_id, cfg.method,
            cfg.network_route from consoles c
            join platforms p on p.id=c.platform_id
            join console_connection_configs cfg on cfg.console_id=c.id
            join ps5_console_selections s on s.id=cfg.ps5_selection_id
            join psn_accounts a on a.id=cfg.psn_account_id
            where c.id=%s and c.deleted_at is null and p.code='PS5'
              and cfg.method='remote_play_native' and cfg.network_route='internet_psn'
              and s.console_id=c.id and s.physical_device_id=c.physical_device_id
              and s.owner_user_id is not distinct from c.owner_user_id
              and s.psn_account_id=a.id and s.invalidated_at is null
              and a.owner_user_id is not distinct from c.owner_user_id
              and a.agent_id=cfg.agent_id and a.status='linked'
              and a.account_id is not null and a.agent_action is null''', (ref.console_id,))
        if row:
            context = [str(row[k]) for k in ('physical_device_id', 'agent_id', 'version',
                                             'method', 'network_route', 'psn_account_id')]
            if ref.settings.get('central_exclusion_context') != context:
                row = None
        if not row:
            raise AppError(409, 'ps5_selection_invalid', 'Associação PS5 indisponível. Consulte novamente.')
        try:
            duid = security.decrypt(row['device_identity_enc'])
            account = row['account_id']
            if (not isinstance(duid, str) or re.fullmatch('[0-9a-f]{64}', duid) is None
                    or not isinstance(account, str) or len(account) != 12):
                raise ValueError()
            # OAuth/cofre persistem base64 de uint64 little-endian; ps5_psn_v1
            # transporta decimal. Converter somente neste envelope privado.
            raw = base64.b64decode(account, validate=True)
            if len(raw) != 8 or base64.b64encode(raw).decode('ascii') != account:
                raise ValueError()
            account = int.from_bytes(raw, 'little')
            if not 0 < account < 2**64:
                raise ValueError()
        except Exception:
            raise AppError(409, 'ps5_selection_invalid', 'Associação PS5 indisponível. Consulte novamente.') from None
        return {'contract': PS5_PSN_CAPABILITY, 'console_id': ref.console_id,
                'physical_device_id': str(row['physical_device_id']),
                'psn_account_id': str(row['psn_account_id']), 'account_id': str(account),
                'device_uid': duid, 'selection_id': str(row['id']), 'revision': row['revision']}
