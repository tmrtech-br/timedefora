"""Adaptadores que delegam ao ConsoleAgent local (PC ao lado do console) via HTTPS.

O ConsoleAgent é quem executa Chiaki-NG / captura HDMI / interface de controle.
Este módulo só fala o protocolo do agente; nenhuma biblioteca de terceiros
(Chiaki, drivers de captura) é importada pela API central.
"""
import math
import logging
from uuid import UUID
from datetime import datetime, timezone

import httpx
from ..core import endpoint_http
from fastapi.encoders import jsonable_encoder

from .contract import (AdapterError, AdapterResult, ConsoleRef, ConsoleStreamingAdapter, StreamMetrics, StreamState,
                       validate_command)

log = logging.getLogger(__name__)


class AgentDelegatingAdapter(ConsoleStreamingAdapter):
    simulated = False
    operational = False  # só após validação real com hardware e autorização
    timeout = 5.0

    def spectator_turn_supported(self, ref):
        """Fail closed for legacy agents, malformed replies and unavailable probes."""
        return self._announces(ref, 'spectator_turn_v1')

    def direct_probe_supported(self, ref):
        return self._announces(ref, 'direct_probe_v1')

    def multiplayer_supported(self, ref):
        return self._announces(ref, 'mel0049_gate_v1') and self._announces(ref, 'mel0049_guest_v1')

    def direct_probe(self, ref, action, payload):
        """Card 422: teste de rede antes do pagamento. Não usa concessão nem toca no vídeo do jogador."""
        if action not in ('offer', 'status'):
            raise AdapterError('invalid_action', 'Ação de teste inválida.')
        self._check(ref)
        try:
            result = httpx.post(f'{ref.agent_endpoint.rstrip("/")}/v1/direct-probe/{action}',
                headers={'Authorization': f'Bearer {ref.agent_token}'}, json=payload,
                timeout=12.0 if action == 'offer' else 3.0)
            body = result.json()
            if result.status_code != 200 or not isinstance(body, dict) or body.get('ok') is not True:
                raise AdapterError('probe_unavailable', 'Teste de conexão indisponível.')
            return body.get('data') or {}
        except (httpx.HTTPError, ValueError):
            raise AdapterError('probe_unavailable', 'Teste de conexão indisponível.') from None

    def _announces(self, ref, capability):
        try:
            self._check(ref)
            response = endpoint_http.get(ref.agent_endpoint.rstrip('/') + '/',
                headers={'Authorization': f'Bearer {ref.agent_token}'}, timeout=2.0)
            payload = response.json() if response.status_code == 200 else None
            capabilities = payload.get('capabilities') if isinstance(payload, dict) else None
            return isinstance(capabilities, list) and capability in capabilities
        except Exception:
            return False

    def spectator_call(self, ref, action, payload, *, timeout=None):
        """Read-only media channel; never acquires/replaces the player's lease."""
        if action not in ('offer', 'renew', 'close'):
            raise AdapterError('invalid_action', 'Ação de espectador inválida.')
        self._check(ref)
        if action == 'offer':
            offer = payload.get('offer') or {}
            description = {'type': offer.get('type'), 'sdp': offer.get('sdp')}
            if offer.get('ice_servers') and self.spectator_turn_supported(ref):
                description['ice_servers'] = offer['ice_servers']
            payload = {**payload, 'offer': description}
        try:
            result = httpx.post(f'{ref.agent_endpoint.rstrip("/")}/v1/spectators/{ref.console_id}/{action}',
                headers={'Authorization': f'Bearer {ref.agent_token}'},
                json={'target': self._target(ref), **payload},
                timeout=timeout if timeout is not None else (8 if action == 'offer' else 2))
            body = result.json()
            if result.status_code != 200 or not isinstance(body, dict) or body.get('ok') is not True:
                log.warning('espectador_negado origem=agente acao=%s status=%s', action, result.status_code)
                raise AdapterError('spectator_unavailable', 'Transmissão de espectador indisponível.')
            return body.get('data') or {}
        except (httpx.HTTPError, ValueError):
            log.warning('espectador_falha origem=transporte acao=%s', action)
            raise AdapterError('spectator_unavailable', 'Transmissão de espectador indisponível.') from None

    def cloud_suspension_status(self, ref: ConsoleRef) -> AdapterResult:
        return self._cloud_suspension(ref, 'status')

    def release_cloud_suspension(self, ref: ConsoleRef, *, expected: dict, request_id: str) -> AdapterResult:
        return self._cloud_suspension(ref, 'release', {'expected': expected, 'request_id': request_id})

    def _cloud_suspension(self, ref: ConsoleRef, action: str, payload: dict | None = None) -> AdapterResult:
        """Canal somente de journal, fora do despacho de transporte/operational_leases."""
        self._check(ref)
        headers = {'Authorization': f'Bearer {ref.agent_token}'}
        base = ref.agent_endpoint.rstrip('/')
        try:
            probe = endpoint_http.get(base + '/', headers=headers, timeout=self.timeout)
            capabilities = probe.json().get('capabilities')
            if probe.status_code != 200:
                raise AdapterError('agent_unavailable', 'Agente indisponível para consultar a suspensão.')
            if not isinstance(capabilities, list) or 'cloud_suspension_v1' not in capabilities:
                raise AdapterError('not_implemented', 'Atualize o agente para reconciliar a suspensão cloud.')
            cloud_target = {'console_identifier': (ref.settings or {}).get('console_identifier')}
            if ref.platform_code == 'PS5' and 'ps5_cloud_v1' in capabilities:
                from ..services.ps5_cloud import binding_for_dispatch
                cloud_binding = binding_for_dispatch(ref, {'capabilities': capabilities})
                if cloud_binding is not None:
                    cloud_target.update({
                        'physical_device_id': str((ref.settings or {}).get('physical_device_id') or ''),
                        'psn_account_id': str((ref.settings or {}).get('psn_account_id') or ''),
                        'ps5_cloud_binding': cloud_binding,
                    })
            response = endpoint_http.post(f'{base}/v1/cloud-suspensions/{ref.console_id}/{action}',
                headers=headers, timeout=self.timeout, json={'target': cloud_target, **(payload or {})})
            result = response.json()
            if response.status_code == 422 and result.get('code') == 'cloud_binding_missing':
                raise AdapterError('cloud_binding_missing', 'Este PS5 ainda não tem vínculo Cloud configurado.')
            if response.status_code == 409:
                raise AdapterError('suspension_changed', 'A suspensão mudou ou está ocupada; consulte novamente.')
            if response.status_code != 200 or result.get('ok') is not True or result.get('simulated') is not False:
                raise AdapterError('suspension_agent_error', 'O agente não confirmou a operação no journal.')
            data = result.get('data')
            if not isinstance(data, dict):
                raise ValueError()
            if action == 'status':
                if type(data.get('active')) is not bool:
                    raise ValueError()
                if data['active']:
                    until = data.get('blocked_until')
                    if (type(until) not in (int, float) or not math.isfinite(until)
                            or not isinstance(data.get('operation_id'), str) or not data['operation_id']):
                        raise ValueError()
                    datetime.fromtimestamp(until, timezone.utc)
            return self._res(result)
        except httpx.HTTPError:
            raise AdapterError('agent_unavailable', 'Agente indisponível; suspensão preservada.') from None
        except (ValueError, TypeError, AttributeError, OverflowError, OSError):
            raise AdapterError('suspension_invalid_receipt', 'Resposta inválida do agente; consulte novamente.') from None

    def _check(self, ref: ConsoleRef) -> None:
        s = ref.settings or {}
        if 'protected_identity' in s and type(s['protected_identity']) is not bool:
            raise AdapterError('not_configured', 'Modo protegido deve ser booleano explícito.')
        if 'screen_guard_enabled' in s and type(s['screen_guard_enabled']) is not bool:
            raise AdapterError('not_configured', 'Proteção de perfil deve ser booleana explícita.')
        if 'console_error_guard_enabled' in s and type(s['console_error_guard_enabled']) is not bool:
            raise AdapterError('not_configured', 'Diagnóstico de tela deve ser booleano explícito.')
        if not ref.agent_endpoint or not ref.agent_token:
            raise AdapterError('not_configured', 'ConsoleAgent não configurado (endpoint/credencial ausentes).')
        try:
            endpoint_http.validate_endpoint(ref.agent_endpoint, agent=True, resolve=False)
        except ValueError:
            raise AdapterError('not_configured', 'Endpoint do ConsoleAgent bloqueado.') from None


    @staticmethod
    def _target(ref: ConsoleRef) -> dict:
        """Onde está o console. Segredos do console (chave de registro, senha) ficam só no agente."""
        s = ref.settings or {}
        route = s.get('network_route') or 'lan'
        target = {'physical_device_id': str(s.get('physical_device_id') or ''), 'route': route, 'host': ref.internal_host if route == 'lan' else s.get('public_host'),
                'spectator_requires_screen_guard': s.get('spectator_requires_screen_guard') is not False,
                'port': s.get('public_port'), 'platform_code': ref.platform_code,
                'console_identifier': s.get('console_identifier'),
                'console_name': s.get('console_name'),
                'console_name_unique': s.get('console_name_unique'),
                # qualidade pedida ao console (usada pelo Remote Play direto)
                'resolution': s.get('resolution'), 'fps': s.get('fps'), 'codec': s.get('codec'),
                'bitrate_kbps': s.get('bitrate_kbps'), 'psn_account_id': str(s.get('psn_account_id') or ''),
                'psn_device_uid': s.get('psn_device_uid'), 'local_host': ref.internal_host, 'standby_after_session': s.get('standby_after_session', True),
                'keep_awake_minutes': s.get('keep_awake_minutes', 15)}
        if ref.platform_code == 'PS5' and route == 'lan':
            target['ps5_lifecycle_enabled'] = (s.get('central_exclusion_enabled') is True
                or type(s.get('central_exclusion_generation')) is int)
        if s.get('protected_identity') is True:
            target.update(protected_identity=True, expected_account_id=s.get('expected_account_id') or '')
        if s.get('screen_guard_enabled') is True:
            target.update(expected_profile_name=s.get('expected_profile_name') or '',
                          profile_version=s.get('profile_version'),
                          profile_name_unique=s.get('profile_name_unique') is True)
        return target

    def _call(self, ref: ConsoleRef, action: str, payload: dict | None = None, timeout: float | None = None) -> dict:
        if action == 'console/prepare' and (ref.settings or {}).get('_preparation_attempt') is not None:
            # A marca só vale enquanto esta chamada ainda não tentou o POST.
            ref._preparation_unsubmitted = True
        self._check(ref)
        from ..services import operational_leases
        from ..core.errors import AppError
        grant = None
        ps5_admission = (self.method == 'remote_play_native' and ref.platform_code == 'PS5'
                         and (ref.settings or {}).get('network_route') == 'internet_psn'
                         and action not in ('health', 'disconnect', 'stream/stop', 'input/revoke'))
        association = None
        cloud_binding = None
        legacy_cleanup = False
        sent_scope = None
        url = f"{ref.agent_endpoint.rstrip('/')}/v1/consoles/{ref.console_id}/{action}"
        try:
            if ps5_admission and action in operational_leases.PASSIVE_ACTIONS:
                try:
                    grant = operational_leases.for_dispatch(ref, action)
                except AppError as exc:
                    raise AdapterError(exc.code, exc.message) from None
                if not grant:
                    # No observation exists: let callers handle unavailability.
                    raise AdapterError('operation_lease_required',
                        'Leitura indisponível sem concessão operacional PS5 vigente.')
            guard = (ref.settings or {}).get('screen_guard_enabled') is True
            error_guard = (ref.settings or {}).get('console_error_guard_enabled') is True
            capabilities = None
            needs_lease = ((ref.settings or {}).get('central_exclusion_enabled') is True
                           and action not in operational_leases.PASSIVE_ACTIONS)
            diagnostic_cleanup = action == 'disconnect' and (payload or {}).get('diagnostic_only') is True
            idle_cleanup = action == 'disconnect' and (payload or {}).get('idle_only') is True
            preparation_cleanup = (ref.settings or {}).get('_preparation_cleanup') is True
            unleased_cleanup = (ref.settings or {}).get('_preparation_unleased_cleanup') is True
            unleased_prepare = action == 'console/prepare' and (ref.settings or {}).get('_preparation_attempt') is not None
            linked_recognition = ((payload or {}).get('game') or {}).get('row_name_verified') is True
            wants_cloud_binding = (
                ref.platform_code == 'PS5'
                and (ref.settings or {}).get('has_ps5_cloud_binding') is True
                and action not in ('disconnect', 'stream/stop', 'input/revoke', 'preparation/status')
            )
            if (ref.settings or {}).get('protected_identity') is True or guard or error_guard or needs_lease or ps5_admission or diagnostic_cleanup or idle_cleanup or preparation_cleanup or unleased_cleanup or unleased_prepare or linked_recognition or wants_cloud_binding:
                # Não enviar comandos a uma versão que ignore o campo novo.
                probe = endpoint_http.get(ref.agent_endpoint.rstrip('/') + '/',
                                 headers={'Authorization': f'Bearer {ref.agent_token}'}, timeout=self.timeout)
                try:
                    capabilities = probe.json().get('capabilities', [])
                    protected = (ref.settings or {}).get('protected_identity') is True or guard
                    supported_base = (probe.status_code == 200 and isinstance(capabilities, list)
                                 and (not (protected or error_guard) or 'strict_pairing_v1' in capabilities)
                                 and (not guard or 'screen_guard' in capabilities)
                                 and (not error_guard or 'console_error_guard' in capabilities)
                                 and (not ps5_admission or 'ps5_psn_v1' in capabilities)
                                 and (not diagnostic_cleanup or 'diagnostic_cleanup_v1' in capabilities)
                                 and (not idle_cleanup or 'idle_cleanup_v1' in capabilities)
                                 and (not preparation_cleanup or 'preparation_cleanup_v1' in capabilities)
                                 and (not linked_recognition or 'linked_game_recognition_v1' in capabilities)
                                 and (not needs_lease or operational_leases.CAPABILITY in capabilities))
                    supported = (supported_base
                                 and (not preparation_cleanup or 'preparation_cleanup_receipt_v2' in capabilities)
                                 and (not unleased_cleanup or 'preparation_cleanup_unleased_v1' in capabilities))
                except (ValueError, TypeError, AttributeError):
                    supported_base = False
                    supported = False
                if not supported:
                    snapshot = (ref.settings or {}).get('_preparation_cleanup_snapshot')
                    legacy_scoped_stop = (action == 'stream/stop' and isinstance(payload, dict)
                        and payload.get('preparation_only') is True and not payload.get('session_id')
                        and isinstance(snapshot, dict) and type(snapshot.get('attempts')) is int
                        and snapshot['attempts'] > 0 and isinstance(snapshot.get('reservation_id'), str)
                        and bool(snapshot['reservation_id'])
                        and payload.get('reservation_id') == snapshot['reservation_id'])
                    if ((preparation_cleanup or unleased_cleanup) and supported_base and legacy_scoped_stop
                            and 'preparation_cleanup_v1' in capabilities):
                        # O agente antigo respeita o escopo por reserva, mas não
                        # fornece a prova necessária para liberar o bloqueio.
                        legacy_cleanup = True
                    elif preparation_cleanup or unleased_cleanup:
                        raise AdapterError('not_implemented', 'ConsoleAgent sem recibo de limpeza compatível; procure o suporte.')
                    else:
                        raise AdapterError('not_implemented', 'ConsoleAgent sem suporte à proteção exigida de QA.')
            try:
                if ps5_admission:
                    from ..services.ps5_psn import association_for_dispatch
                    association = association_for_dispatch(ref, {'capabilities': capabilities},
                        {'action': action, 'session_id': (payload or {}).get('session_id')})
                if wants_cloud_binding and isinstance(capabilities, list) and 'ps5_cloud_v1' in capabilities:
                    from ..services.ps5_cloud import binding_for_dispatch
                    cloud_binding = binding_for_dispatch(ref, {'capabilities': capabilities})
                if action == 'script/test':
                    from ..core.permissions import action_key
                    operation = 'detect' if (payload or {}).get('game', {}).get('detect') else 'test'
                    ref.settings['central_exclusion_job_permission'] = action_key('POST',
                        '/admin/consoles/{console_id}/launch-scripts/{game_id}/'+operation)
                if grant is None:
                    grant = operational_leases.for_dispatch(ref, action)
                if preparation_cleanup and not grant:
                    raise AdapterError('operation_cleanup_pending', 'Aguarde a confirmação da limpeza da concessão operacional.')
                if unleased_cleanup and grant:
                    raise AdapterError('operation_cleanup_pending', 'Outra concessão está ativa neste console.')
                if ps5_admission and not grant:
                    raise AdapterError('operation_lease_required', 'Concessão operacional PS5 obrigatória.')
            except AppError as exc:
                raise AdapterError(exc.code, exc.message) from None
            if grant and not needs_lease:
                if capabilities is None:
                    probe = endpoint_http.get(ref.agent_endpoint.rstrip('/') + '/',
                                      headers={'Authorization': f'Bearer {ref.agent_token}'}, timeout=self.timeout)
                    try:
                        capabilities = probe.json().get('capabilities', []) if probe.status_code == 200 else []
                    except (ValueError, TypeError, AttributeError):
                        capabilities = []
                if not isinstance(capabilities, list) or operational_leases.CAPABILITY not in capabilities:
                    raise AdapterError('not_implemented', 'ConsoleAgent sem suporte à concessão operacional exigida.')
            payload = dict(payload or {})
            private_multiplayer = payload.pop('_multiplayer', None)
            body = jsonable_encoder({'method': self.method, 'target': self._target(ref), **payload})
            if association is not None:
                # Payload de chamada não pode substituir a associação validada.
                body['target'] = self._target(ref) | {'ps5_association': association}
            if cloud_binding is not None:
                body['target'] = {**body['target'], 'ps5_cloud_binding': cloud_binding}
            if grant:
                body['operational_lease'] = grant
            elif action == 'console/prepare' and ref.settings.get('_preparation_attempt') is not None:
                body['preparation_receipt_scope'] = {
                    'console_id': ref.console_id, 'reservation_id': ref.settings.get('_preparation_reservation_id'),
                    'attempt': ref.settings['_preparation_attempt']}
            elif unleased_cleanup:
                snapshot = ref.settings['_preparation_cleanup_snapshot']
                body['preparation_receipt_scope'] = {
                    'console_id': ref.console_id, 'reservation_id': snapshot['reservation_id'],
                    'attempt': snapshot['attempts']}
                if ref.settings.get('_preparation_unleased_manual') is True:
                    body['preparation_manual_resolution'] = True
            if ps5_admission and grant:
                gate_generation = grant.get('multiplayer_gate_generation')
                if gate_generation is not None:
                    if not isinstance(capabilities, list) or 'mel0049_gate_v1' not in capabilities:
                        raise AdapterError('not_implemented', 'ConsoleAgent sem suporte à trava multiplayer.')
                    body['multiplayer_gate_generation'] = gate_generation
            if private_multiplayer is not None:
                if (action != 'console/prepare' or not ps5_admission or not grant
                        or type(grant.get('multiplayer_gate_generation')) is not int
                        or not isinstance(capabilities, list) or 'mel0049_guest_v1' not in capabilities
                        or not isinstance(private_multiplayer, dict)
                        or set(private_multiplayer) != {'player_count', 'guest_account_id'}
                        or type(private_multiplayer['player_count']) is not int
                        or private_multiplayer['player_count'] != 2
                        or not isinstance(private_multiplayer['guest_account_id'], str)):
                    raise AdapterError('not_implemented', 'ConsoleAgent sem capacidade multiplayer autorizada.')
                body['target']['multiplayer'] = private_multiplayer
            if action == 'console/prepare':
                ref._preparation_unsubmitted = False
                sent_scope = body.get('preparation_receipt_scope')
            r = endpoint_http.post(url, json=body,
                           headers={'Authorization': f'Bearer {ref.agent_token}'}, timeout=timeout or self.timeout)
        except httpx.TimeoutException:
            raise AdapterError('agent_unreachable', 'O console demorou para responder (pode estar reconectando). Tente de novo em alguns segundos.')
        except httpx.HTTPError:
            raise AdapterError('agent_unreachable', 'Não foi possível falar com o computador que controla o console. A equipe foi avisada; tente de novo em instantes.')
        if r.status_code >= 400:
            try:
                body = r.json()
            except ValueError:
                body = {}
            msg = str(body.get('message') or body.get('detail') or f'ConsoleAgent respondeu {r.status_code}.')
            if body.get('code') == 'preparation_cleanup_pending':
                error = AdapterError('preparation_cleanup_pending', 'Limpeza anterior pendente; procure o suporte.')
                scope = body.get('attempt_scope')
                if (action == 'console/prepare' and isinstance(capabilities, list)
                        and 'preparation_cleanup_unleased_v1' in capabilities
                        and body.get('not_started') is True and isinstance(scope, dict)
                        and isinstance(sent_scope, dict) and scope == sent_scope
                        and type(scope.get('attempt')) is int):
                    ref._preparation_unsubmitted = True
                    try:
                        error.blocking_reservation_id = str(UUID(body.get('blocking_reservation_id')))
                    except (ValueError, TypeError, AttributeError):
                        pass
                raise error
            if r.status_code == 501 or body.get('code') == 'not_implemented':
                raise AdapterError('not_implemented', msg)
            if body.get('code') in ('input_revoked', 'blocked_command', 'invalid_command', 'invalid_offer'):
                raise AdapterError(body['code'], msg)          # recusa de negócio do agente (não é credencial)
            if r.status_code == 401 or body.get('code') == 'unauthorized':
                raise AdapterError('agent_error', 'ConsoleAgent recusou a credencial (token API→agente). Rotacione os tokens e atualize o agente.')
            raise AdapterError('agent_error', msg)
        if legacy_cleanup:
            raise AdapterError('not_implemented', 'Stop enviado sem recibo compatível; limpeza pendente. Procure o suporte.')
        result = r.json()
        # Consumir recibo privado; não repassar concessões ao navegador/logs.
        receipt = (result.get('data') or {}).pop('operational_cleanup', None)
        unleased_receipt = (result.get('data') or {}).pop('preparation_cleanup', None)
        manual_ack = (result.get('data') or {}).pop('preparation_manual_resolution', None)
        if unleased_cleanup:
            snapshot = ref.settings['_preparation_cleanup_snapshot']
            expected_scope = {'console_id': ref.console_id, 'reservation_id': snapshot['reservation_id'],
                              'attempt': snapshot['attempts']}
            manual_valid = (ref.settings.get('_preparation_unleased_manual') is True and isinstance(manual_ack, dict)
                            and type(manual_ack.get('attempt')) is int and manual_ack == expected_scope)
            receipt_valid = (isinstance(unleased_receipt, dict) and type(unleased_receipt.get('attempt')) is int
                             and unleased_receipt == expected_scope)
            if result.get('ok') is not True or result.get('simulated') is not False or not (manual_valid or receipt_valid):
                raise AdapterError('operation_cleanup_pending', 'Aguarde a confirmação da limpeza do preparo.')
            ref._preparation_unleased_confirmed = receipt_valid
            ref._preparation_unleased_manual_confirmed = manual_valid
        if grant and action in operational_leases.CLEANUP_ACTIONS and result.get('ok') is True:
            confirmed = (isinstance(receipt, dict) and receipt.get('generation') == grant['generation']
                         and receipt.get('binding') == grant['binding'])
            snapshot = (ref.settings or {}).get('_preparation_cleanup_snapshot')
            if preparation_cleanup:
                scope = receipt.get('preparation') if isinstance(receipt, dict) else None
                confirmed = (confirmed and result.get('simulated') is False and isinstance(snapshot, dict)
                    and type(receipt.get('generation')) is int and isinstance(scope, dict)
                    and type(scope.get('attempt')) is int and scope == {
                        'reservation_id': snapshot.get('reservation_id'), 'attempt': snapshot.get('attempts')})
            released = operational_leases.release(grant, confirmed=confirmed,
                **({'preparation': snapshot} if snapshot else {}))
            if released:
                ref.settings.pop('central_exclusion_generation', None)
            if not confirmed or (preparation_cleanup and not released):
                raise AdapterError('operation_cleanup_pending', 'Aguarde a confirmação da limpeza da concessão operacional.')
        return result

    def _res(self, data: dict) -> AdapterResult:
        state = data.get('state')
        return AdapterResult(ok=bool(data.get('ok')), simulated=bool(data.get('simulated', False)),
                             message=str(data.get('message', '')), state=StreamState(state) if state else None,
                             data=data.get('data', {}))

    def discover_console(self, ref):
        return self._res(self._call(ref, 'discover', self._target(ref)))  # campos no topo: compatível com o agente v0.1
    def discover_lan(self, ref: ConsoleRef) -> AdapterResult:
        return self._res(self._call(ref, 'discover-lan'))

    def pair_console(self, ref, code): return self._res(self._call(ref, 'pair', {'code': code}))
    def connect(self, ref): return self._res(self._call(ref, 'connect', {'settings': ref.settings}))
    def poll_connection(self, ref):
        return self._res(self._call(ref, 'connect', {'settings': ref.settings, 'poll_only': True}))
    def start_stream(self, ref, session_id):
        from ..services.profile_guard import require_live, enabled
        require_live(self, ref, session_id, starting=True)
        payload = {'session_id': session_id}
        if ref.settings.get('require_media') is True:
            payload['require_media'] = True
        if ref.settings.get('control_epoch') is not None:
            payload['control_epoch'] = ref.settings['control_epoch']
        res = self._res(self._call(ref, 'stream/start', payload))
        if enabled(ref):
            if not res.ok or res.simulated:
                raise AdapterError('profile_unconfirmed', 'O agente não liberou a sessão protegida.')
            require_live(self, ref, session_id)
        return res
    def stop_stream(self, ref, session_id, standby=False, keep_connected=False):
        # standby=True: o agente pede repouso ao console (hoje só na rota PSN) e encerra a conexão.
        return self._res(self._call(ref, 'stream/stop', {'session_id': session_id, 'standby': bool(standby), 'keep_connected': keep_connected},
                                    timeout=15.0 if standby else None))
    def stop_preparation(self, ref, reservation_id='', *, standby=True):
        snapshot = (ref.settings or {}).get('_preparation_cleanup_snapshot')
        scope = {'preparation_attempt': snapshot['attempts']} if snapshot else {}
        return self._res(self._call(ref, 'stream/stop', {'session_id': '', 'standby': bool(standby),
                              'preparation_only': True, 'reservation_id': str(reservation_id or ''), **scope}, timeout=15.0))

    @staticmethod
    def _video_60fps(ref):
        """Parâmetro do painel (card 449); ausente mantém o contrato antigo."""
        value = (ref.settings or {}).get('video_60fps')
        return {} if value is None else {'video_60fps': value is True}

    def get_stream_status(self, ref, session_id):
        return self._res(self._call(ref, 'stream/status', {'session_id': session_id, **self._video_60fps(ref)}))

    def get_metrics(self, ref, session_id=None):
        if ref.settings is not None:
            ref.settings['_session_metrics'] = session_id is not None
        payload = self._call(ref, 'metrics', {'session_id': session_id})
        if session_id is not None and ref.settings is not None:
            state = payload.get('ps5_screen_recovery')
            if state == 'wrong_game':   # card 476: o vídeo segue coberto até a API encerrar a sessão
                state = 'reopening'
            ref.settings['_ps5_screen_recovery'] = state if state in ('checking', 'reopening', 'failed', 'released', 'confirmed') else None
        d = payload.get('metrics', {})
        allowed = StreamMetrics.__dataclass_fields__.keys()
        return StreamMetrics(**{k: v for k, v in d.items() if k in allowed})

    def send_input(self, ref, session_id, command):
        from ..services.profile_guard import enabled
        extra = {'generation': ref.settings.get('profile_generation')} if enabled(ref) else {}
        return self._res(self._call(ref, 'input', {'session_id': session_id, 'command': validate_command(command),
                        'input_policy': ref.settings.get('input_policy', {}), **extra}))

    def revoke_input(self, ref, session_id):
        epoch = (ref.settings or {}).get('control_epoch')
        return self._res(self._call(ref, 'input/revoke', {'session_id': session_id,
                         **({'control_epoch': epoch} if epoch is not None else {})}))

    def webrtc_offer(self, ref, session_id, offer, max_kbps=None):
        from ..services.profile_guard import require_live
        require_live(self, ref, session_id)
        # O agente coleta os candidatos de rede (STUN) antes de responder: pode levar alguns segundos.
        return self._res(self._call(ref, 'stream/webrtc', {'session_id': session_id, 'offer': offer, 'video_max_kbps': max_kbps,
                        'input_policy': ref.settings.get('input_policy', {}), **self._video_60fps(ref)},
                                    timeout=40.0))
    def disconnect(self, ref, *, diagnostic_only=False):
        return self._res(self._call(ref, 'disconnect', {'diagnostic_only': True} if diagnostic_only else None))
    def cleanup_idle_connection(self, ref):
        return self._res(self._call(ref, 'disconnect', {'idle_only': True}))
    def health_check(self, ref): return self._res(self._call(ref, 'health'))
    def preparation_stage(self, ref, reservation_id):
        if not self._announces(ref, 'preparation_stage_v1'):
            return None
        result = self._call(ref, 'preparation/status', {'reservation_id': str(reservation_id)}, timeout=2.0)
        data = result.get('data')
        stage = data.get('stage') if result.get('ok') is True and isinstance(data, dict) else None
        allowed = ('device_validated', 'session_created',
                   'console_join', 'control_ack', 'media_video')
        return stage if isinstance(stage, str) and stage in allowed else None
    def test_video_audio(self, ref): return self._res(self._call(ref, 'test/video-audio'))
    def test_controls(self, ref):
        # Repouso, dois deslocamentos/retornos e OCR precisam de mais que os 5s padrão.
        # Inclui até duas tentativas de encerrar a conexão (8s cada) depois da medição.
        return self._res(self._call(ref, 'test/controls', timeout=45.0))

    def prepare_console(self, ref, game):
        # Repassa tudo que o agente usa para abrir o jogo: sem title_id/title_name ele cairia em "Sem roteiro para abrir".
        keys = ('id', 'slug', 'title', 'launch', 'title_id', 'title_name', 'max_tiles', 'settle_seconds', 'reservation_id',
                'reconnect_timeout_seconds', 'recovery_session_id', 'profile_generation_floor')
        if 'preparation_remaining_seconds' in game and self._announces(ref, 'preparation_budget_v1'):
            keys += ('preparation_remaining_seconds',)
        key = '_preparation_reservation_id'
        missing = object()
        previous = ref.settings.get(key, missing)
        attempt_key = '_preparation_attempt'
        previous_attempt = ref.settings.get(attempt_key, missing)
        if game.get('reservation_id'):
            ref.settings[key] = str(game['reservation_id'])
        if game.get('_preparation_attempt') is not None:
            ref.settings[attempt_key] = game['_preparation_attempt']
        try:
            dispatch = {'game': {k: game.get(k) for k in keys if k in game}, 'settings': ref.settings}
            if game.get('_multiplayer') is not None:
                dispatch['_multiplayer'] = game['_multiplayer']
            res = self._res(self._call(ref, 'console/prepare', dispatch))
            # Agentes antigos não publicam a prova: preserva o protocolo anterior.
            if res.ok and isinstance(res.data, dict) and 'media_readiness_v1' in res.data:
                current = self.get_stream_status(ref, '')
                data = current.data if isinstance(current.data, dict) else {}
                if (res.simulated or current.simulated or not current.ok
                        or res.data['media_readiness_v1'] is not True or data.get('media_readiness_v1') is not True):
                    raise AdapterError('media_unconfirmed', 'Inconclusivo: sem quadro atual do console no agente. '
                                       'Peça ao dono para conferir a rede/IP e o registro e refazer o preparo.')
            return res
        finally:
            # O vínculo pertence ao dispatch, não à configuração comparada em
            # _persist_attempt. Preservar a geração efetivamente adquirida.
            if previous is missing:
                ref.settings.pop(key, None)
            else:
                ref.settings[key] = previous
            if previous_attempt is missing:
                ref.settings.pop(attempt_key, None)
            else:
                ref.settings[attempt_key] = previous_attempt

    # Roteiros de abertura (painel): testar no console, acompanhar e capturar a tela para montar o roteiro.
    def script_test(self, ref, game):
        # O agente responde "em andamento" só depois de preparar o trabalho (card 520).
        return self._call(ref, 'script/test', {'game': game, 'settings': ref.settings}, timeout=20.0)

    def script_status(self, ref):
        return self._call(ref, 'script/status', {'settings': ref.settings})

    def secondscreen_pair(self, ref, pin):
        return self._call(ref, 'secondscreen/pair', {'pin': pin, 'settings': ref.settings}, timeout=30.0)

    def screen_snapshot(self, ref):
        return self._call(ref, 'screen/snapshot', {'settings': ref.settings}, timeout=30.0)


class ChiakiWebRemotePlayAdapter(AgentDelegatingAdapter):
    """EXPERIMENTAL. Requer ConsoleAgent com Chiaki-NG(-Web) instalado em processo isolado,
    análise da licença AGPL-3.0 e autorização de uso. Não validado com hardware."""
    method = 'remote_play_chiaki'
    label = 'Remote Play — Chiaki (experimental)'

    def _check(self, ref):
        if ref.platform_code not in ('PS4', 'PS5'):
            raise AdapterError('unsupported_platform', 'Remote Play via Chiaki só é aplicável a PS4/PS5.')
        super()._check(ref)


class DirectRemotePlayAdapter(AgentDelegatingAdapter):
    """EXPERIMENTAL. O ConsoleAgent fala o protocolo Remote Play direto com o console (biblioteca pyremoteplay
    incorporada, GPL-3.0): sem chiaki-ng, sem janelas, um controle próprio por console — vários consoles por PC.
    Só rede local. Não validado com hardware."""
    method = 'remote_play_direct'
    label = 'Remote Play direto (experimental)'

    def _check(self, ref):
        if ref.platform_code not in ('PS4', 'PS5'):
            raise AdapterError('unsupported_platform', 'Remote Play só é aplicável a PS4/PS5.')
        if ((ref.settings or {}).get('network_route') or 'lan') != 'lan':
            raise AdapterError('not_configured', 'O Remote Play direto funciona só na rede local do agente.')
        super()._check(ref)


class NativePsnOrLanRemotePlayAdapter(AgentDelegatingAdapter):
    """LAN existente e PSN; PS5 exige chave estrita, associação privada e concessão."""
    method = 'remote_play_native'
    label = 'Remote Play nativo'

    def _check(self, ref):
        if ref.platform_code not in ('PS4', 'PS5'):
            raise AdapterError('unsupported_platform', 'Remote Play funciona apenas em PS4/PS5.')
        super()._check(ref)

    def _call(self, ref, action, payload=None, timeout=None):
        if (action not in ('health', 'disconnect', 'stream/stop', 'input/revoke') and ref.platform_code != 'PS4'
                and (ref.settings or {}).get('network_route') == 'internet_psn'):
            if ((ref.settings or {}).get('central_exclusion_enabled') is not True
                    and type((ref.settings or {}).get('central_exclusion_generation')) is not int):
                raise AdapterError('not_implemented',
                    'O transporte nativo via PSN está disponível para PS4.')
        return super()._call(ref, action, payload, timeout)


class HdmiCaptureAdapter(AgentDelegatingAdapter):
    """Captura HDMI (vídeo/áudio) + canal de controle SEPARADO. Não validado com hardware."""
    method = 'hdmi_capture'
    label = 'Placa de captura HDMI + controle separado'

    def _check(self, ref):
        if not ref.capture_device_identifier:
            raise AdapterError('not_configured', 'Selecione a capturadora HDMI.')
        if not ref.control_adapter_identifier:
            raise AdapterError('not_configured', 'HDMI não controla o console: selecione um canal de controle separado.')
        super()._check(ref)


class NativeRemotePlayAdapter(ConsoleStreamingAdapter):
    """GameBridge Native — FUTURO. Não operacional; todos os métodos recusam."""
    method = 'native_remote_play'
    label = 'GameBridge Native (futuro, não operacional)'

    def _no(self, *a, **k):
        raise AdapterError('not_implemented', 'GameBridge Native ainda não foi desenvolvido.')

    discover_console = pair_console = connect = start_stream = stop_stream = _no
    get_stream_status = send_input = revoke_input = disconnect = _no

    def get_metrics(self, ref, session_id=None):
        return StreamMetrics()

    def health_check(self, ref):
        return AdapterResult(ok=False, simulated=False, message='Não operacional.', state=StreamState.UNAVAILABLE)
