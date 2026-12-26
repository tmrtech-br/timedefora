# SPDX-License-Identifier: AGPL-3.0-only
"""Ciclo PSN PS4 e protótipo PS5 opt-in, da sinalização à mídia decodificada."""
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from threading import Lock
import asyncio

from ..remote.control_probe import select_control_candidate
from ..remote.holepunch import PunchFailed
from . import close_trace
from .media import open_ps4_media
from .negotiation import (
    accept_control_candidate, confirm_control_offer, open_control_candidates, open_control_rudp,
    open_remote_peer, wait_for_media_offer,
)
from .play_session import Ps4Control, authenticate_ps4_control, initialize_ps4_session
from .registration import register_ps4
from consoleagent import identity


_reserved_accounts = set()
_account_owners = {}
_reserved_devices = set()
_reservation_lock = Lock()


class PsnAccountBusy(ConnectionError):
    """Uma tarefa viva ainda possui a conta; repetir não resolve a disputa."""
    retryable = False

    def __init__(self):
        super().__init__('Existe uma sessão anterior da conta PSN ainda ativa; encerre ou aguarde.')


def all_networks_symmetric(networks):
    """Só 'symmetric' comprovado em todas; 'unknown' (STUN inconclusivo) nunca conta."""
    return bool(networks) and all(n is not None and getattr(n[0], 'nat_kind', None) == 'symmetric' for n in networks)


@asynccontextmanager
async def _open_udp_path(client, token, peer, platform, notifications, offer, progress,
                         *, stage='control_udp', local_identity=None, peer_options=None):
    """Tenta caminhos isolados sem alterar a rota global do host."""
    from .network import open_networks
    async with AsyncExitStack() as stack:
        if platform == 'PS5':
            local = (next((c['addr'] for c in local_identity['candidate'] if c['type'] == 'LOCAL'), None)
                     if local_identity else None)
            networks = await stack.enter_async_context(open_networks(local_address=local, **(peer_options or {})))
            if all_networks_symmetric(networks):
                # Aviso imediato: a tentativa abaixo é a única confirmação (o runtime não repete).
                progress('network_symmetric', 'Todas as redes testadas indicam NAT simétrico; '
                         'a conexão provavelmente falhará. Tentando uma vez para confirmar; '
                         'se falhar, use outra rede (hotspot) ou a rota local.')
        else:
            networks = [None]
        for index, network in enumerate(networks):
            # Contexto separado fecha a oferta anterior antes de anunciar outra rede.
            async with AsyncExitStack() as attempt:
                args = {'local_identity': local_identity} if local_identity else {}
                if network is not None:
                    args['network'] = network
                    kind = network[0].nat_kind
                    progress('network_probe', f'Rede UDP {index + 1}/{len(networks)}: '
                             + {'stable': 'mapeamento STUN estável (CGNAT não descartado).',
                                'unknown': 'resultado STUN inconclusivo.',
                                'symmetric': 'indício de NAT simétrico; tentando como fallback.'}[kind])
                    if getattr(network[0], 'shared_address', False):
                        progress('network_probe', 'Endereço compartilhado RFC 6598 detectado; possível CGNAT, tentativa mantida como fallback.')
                udp, message = await attempt.enter_async_context(
                    open_control_candidates(client, token, peer, platform, notifications, offer, **args))
                try:
                    selected = await select_control_candidate(udp, message['connRequest'], offer.request['connRequest'])
                except OSError as failure:
                    exc = (failure if isinstance(failure, PunchFailed) else
                           PunchFailed(reason='symmetric_nat' if getattr(udp, 'nat_kind', None) == 'symmetric'
                                       else 'udp_blocked'))
                    exc.stage = stage
                    # Só 'symmetric_nat' marca all_symmetric. 'udp_blocked' em rede simétrica mantém o fluxo
                    # antigo (retentativas): direção segura, pois a ausência de resposta não prova o NAT.
                    if exc.reason == 'symmetric_nat' and all_networks_symmetric(networks):
                        exc.all_symmetric = True
                    if exc.reason != 'invalid_candidates' and index + 1 < len(networks):
                        progress('network_fallback', f'UDP sem resposta na rede {index + 1}; tentando próxima rede.')
                        continue
                    progress(stage, exc.safe_message)
                    if exc is failure:
                        raise
                    raise exc from failure
                yield udp, message, selected
                return


@contextmanager
def reserve_ps4_account(account_id):
    try:
        owner = asyncio.current_task()
    except RuntimeError:
        owner = None
    reservation = (owner, object())
    with _reservation_lock:
        previous = _account_owners.get(account_id)
        if previous is not None and previous[0] is not None and previous[0].done():
            _reserved_accounts.discard(account_id)
            del _account_owners[account_id]
        if account_id in _reserved_accounts:
            raise PsnAccountBusy()
        _reserved_accounts.add(account_id)
        _account_owners[account_id] = reservation
    try:
        yield
    finally:
        with _reservation_lock:
            # Um finally atrasado nunca pode liberar a reserva de uma nova tarefa.
            if _account_owners.get(account_id) is reservation:
                _account_owners.pop(account_id)
                _reserved_accounts.discard(account_id)


@contextmanager
def reserve_psn_identity(account_id, duid, *, record_id=None):
    from .native import normalize_duid
    device = normalize_duid(duid)
    accounts = {account_id, record_id} - {None}
    with _reservation_lock:
        if accounts & _reserved_accounts or device in _reserved_devices:
            raise ConnectionError('Conta ou dispositivo PSN já em uso.')
        _reserved_accounts.update(accounts)
        _reserved_devices.add(device)
    try:
        from .lease import reserve_process_keys
        with reserve_process_keys([f'account:{a}' for a in accounts] + [f'device:{device}']):
            yield
    finally:
        with _reservation_lock:
            _reserved_accounts.difference_update(accounts)
            _reserved_devices.discard(device)


@asynccontextmanager
async def open_ps4_connection(client, token, receiver, progress, *, resolution='720p', fps=30, quality='medium',
                              identity_target=None):
    async with open_psn_connection(client, token, receiver, progress, resolution=resolution,
                                   fps=fps, quality=quality, identity_target=identity_target) as session:
        yield session


@asynccontextmanager
async def open_psn_connection(client, token, receiver, progress, *, platform='PS4', duid=None,
                              enabled=False, expected_account=None, resolution='720p', fps=30,
                              quality='medium', identity_target=None, ps5_fps60=False):
    if platform not in ('PS4', 'PS5'):
        raise ValueError('Plataforma PSN inválida.')
    if platform == 'PS5':
        from .native import normalize_duid, require_device
        from .devices import list_psn_devices
        if enabled is not True or not expected_account:
            raise ValueError('Protótipo PS5 PSN sem autorização explícita.')
        duid = normalize_duid(duid)
        require_device(await list_psn_devices(client, token), duid)
        progress('device_validated', 'Dispositivo autorizado encontrado na conta.')
    profile = {'platform': platform} if platform == 'PS5' else {}
    async with AsyncExitStack() as stack:
        # A pilha desmonta na ordem inversa: cada marca é registrada depois de abrir a etapa
        # e, por isso, roda logo antes de ela fechar.
        trace = close_trace.current.get()

        def closing(step):
            if trace is not None:
                stack.callback(trace.enter, step)

        if trace is not None:
            stack.callback(trace.finish)
        if platform == 'PS5':
            from .private_logs import private_ps5_logs
            from .network import monitor_firewall
            stack.enter_context(private_ps5_logs())
            await stack.enter_async_context(monitor_firewall(progress))
            closing('firewall')
        peer_args = {'duid': duid, 'progress': progress, 'expected_account': expected_account} if platform == 'PS5' else {}
        peer, notifications = await stack.enter_async_context(open_remote_peer(client, token, platform, **peer_args))
        closing('sessao_psn')
        if platform == 'PS5' and (peer.duid.lower() != duid or peer.session.account_id != expected_account):
            raise ValueError('Identidade da sessão PSN divergente da autorização local.')
        if identity_target is not None:
            check_identity(identity_target, account=peer.session.account_id, duid=peer.duid)
        progress('console_join', f'O {platform} entrou na sessão PSN e enviou o DUID.',
                 None if identity_target is not None or platform == 'PS5' else peer.duid)
        offer = await confirm_control_offer(client, token, peer, platform, notifications)
        count = len(offer.request['connRequest']['candidate'])
        progress('control_ack', f'Oferta de controle com {count} candidato(s) confirmada.')
        udp, message, selected = await stack.enter_async_context(
            _open_udp_path(client, token, peer, platform, notifications, offer, progress)
        )
        closing('udp_controle')
        own, remote = message['connRequest'], offer.request['connRequest']
        kind = selected.get('type')
        kind = kind if kind in ('LOCAL', 'STATIC', 'STUN', 'DERIVED') else 'desconhecido'
        progress('control_udp', f'O {platform} respondeu ao desafio UDP ({kind}).')
        await accept_control_candidate(client, token, peer, platform, notifications, udp, message, remote, selected)
        progress('control_accept', f'O {platform} confirmou o endereço UDP de controle.')
        channel, counter = await stack.enter_async_context(open_control_rudp(udp, selected, own, remote))
        closing('rudp_controle')
        progress('control_rudp', f'O {platform} confirmou a abertura do canal RUDP.')
        local = next(item['addr'] for item in own['candidate'] if item['type'] == 'LOCAL')
        registration = await register_ps4(channel, counter, peer, offer.custom_data, local, **profile)
        if identity_target is not None:
            check_identity(identity_target, account=peer.session.account_id, duid=peer.duid, mac=registration.mac)
        progress('remote_registration', f'O {platform} aceitou o registro remoto.')
        nonce = await initialize_ps4_session(channel, registration, **profile)
        progress('remote_session_init', f'O {platform} aceitou a abertura da sessão Remote Play.')
        cipher, initial = await authenticate_ps4_control(channel, registration, nonce, **profile)
        control = Ps4Control(channel, cipher, initial)
        control.platform = platform
        stack.push_async_callback(control.close)
        closing('canal_controle')
        progress('control_authenticated', f'O {platform} autenticou o canal de controle.')

        media_offer = await wait_for_media_offer(client, token, peer, notifications, offer, **profile)
        peer_options = {}
        if platform == 'PS5':
            requested = getattr(receiver, 'peer_queue_size', 0)
            if requested:
                peer_options['peer_queue_size'] = requested
            if getattr(receiver, 'video_diagnostics_enabled', False) is True:
                peer_options['diagnostics'] = True
        media_udp, media_message, media_selected = await stack.enter_async_context(
            _open_udp_path(client, token, peer, platform, notifications, media_offer, progress,
                           stage='media_udp', local_identity=own,
                           **({'peer_options': peer_options} if peer_options else {}))
        )
        closing('udp_midia')
        media_own, media_remote = media_message['connRequest'], media_offer.request['connRequest']
        await accept_control_candidate(
            client, token, peer, platform, notifications, media_udp, media_message, media_remote, media_selected,
        )
        progress('media_udp', f'O {platform} confirmou o endereço UDP de mídia.')
        await control.switch_to_media()
        session = await stack.enter_async_context(open_ps4_media(
            media_udp, media_selected, media_own, media_remote, cipher, control.identifier, receiver,
            resolution=resolution, fps=fps, quality=quality,
            progress=progress,
            **(dict(platform=platform, ps5_fps60=ps5_fps60 is True) if platform == 'PS5' else {}),
        ))
        closing('midia')
        session.ps4_control = control          # canal de controle RUDP (repouso ao fim da sessão)
        frame = receiver.latest_video
        progress('media_video', f'O ConsoleAgent decodificou vídeo real do {platform} ({frame.width}×{frame.height}).')
        yield session


_NOT_REGISTERED = object()


def check_identity(target, *, account, duid, mac=_NOT_REGISTERED):
    if identity.account_id(account) != identity.expected(target):
        identity.reject('conta PSN divergente da esperada')
    if identity.device_id(duid, 'duid') != identity.device_id(target.approved_duid, 'duid'):
        identity.reject('DUID divergente da associação aprovada')
    if mac is not _NOT_REGISTERED:
        identity.check_mac(target, mac)
