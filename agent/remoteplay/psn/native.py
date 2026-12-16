# SPDX-License-Identifier: AGPL-3.0-only
"""Guardas do protótipo PS5: identidade explícita, sem fallback."""
import re
import logging
from contextlib import AsyncExitStack, asynccontextmanager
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
async def open_authorized_connection(client, store, target, receiver, progress, *, enabled=False, ps5_1080p=False,
                                     ps5_720p_high=False, ps5_fps60=False):
    if enabled is not True:
        raise ValueError('Protótipo PS5 PSN desabilitado na configuração local.')
    duid = validate_target(target)
    from consoleagent import identity
    from .connection import open_psn_connection, reserve_psn_identity
    from .oauth import request_token
    from .media import MediaNegotiationError, stream_options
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
        log = logging.getLogger('consoleagent.psn_video')
        async with AsyncExitStack() as stack:
            # Do perfil pedido ao conservador; só recusa de mídia passa ao seguinte.
            profiles = [dict(ps5_1080p=True)] if ps5_1080p is True else []
            if ps5_fps60 is True and ps5_1080p is not True:
                # MEL-0132: 60 FPS só em 720p; recusa de mídia cai para os perfis de 30 FPS abaixo.
                profiles.append(dict(ps5_720p_high=ps5_720p_high is True, ps5_fps60=True))
            if ps5_720p_high is True:
                profiles.append(dict(ps5_720p_high=True))
            profiles.append({})
            for index, profile in enumerate(profiles):
                options = stream_options(None, None, None, platform='PS5', **profile,
                                         n8_lab=getattr(receiver, 'n8_passthrough_lab_enabled', False) is True)
                log.info('ps5_psn_video pedida=%s fps=%s quality=%s',
                         options['resolution'], options['fps'], options['quality'])
                try:
                    session = await stack.enter_async_context(open_psn_connection(
                        client, token, receiver, progress, platform='PS5', duid=duid,
                        enabled=True, expected_account=account, **options,
                        **({'ps5_fps60': True} if profile.get('ps5_fps60') is True else {}),
                        identity_target=target if identity.enabled(target) else None))
                    break
                except MediaNegotiationError:
                    if index == len(profiles) - 1:
                        raise
                    log.warning('ps5_psn_video pedida=%s quality=%s recebida=indisponivel acao=retentar_720p',
                                options['resolution'], options['quality'])
                    # O contexto anterior já fechou seus canais. A tentativa conservadora
                    # negocia canais novos, mantendo a reserva de identidade existente.
                    if hasattr(receiver, 'discard_media'):
                        receiver.discard_media()
                    elif receiver is not None:
                        receiver.latest_video = None
            try:    # MEL-0135: taxa que o PS5 realmente entrega (a trilha do agente precisa declarar a mesma)
                receiver.source_fps = int(options['fps'])
            except (AttributeError, TypeError, ValueError):
                pass
            frame = getattr(receiver, 'latest_video', None)
            log.info('ps5_psn_video pedida=%s recebida=%sx%s', options['resolution'],
                     getattr(frame, 'width', 0), getattr(frame, 'height', 0))
            yield session
