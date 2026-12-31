"""API HTTP do agente: recebe os comandos da API LocaPlay (protocolo de backend/app/gamebridge/agent_client.py).

POST /v1/consoles/{console_id}/{acao}   Authorization: Bearer <token API→agente>
Resposta: {"ok": bool, "simulated": false, "message": str, "state": str|null, "data": {...}}
O corpo traz "target": {route, host, platform_code, console_identifier} enviado pela API.
"""
from __future__ import annotations

import hmac
import weakref
import asyncio
import threading
from .restart_guard import (AdmissionGate, AdmissionMiddleware, REFUSAL, RestartRecovery, RestartVigia,
                            is_admission)
from .telemetry import event, recent_logs, stage_context as lifecycle_context
import importlib.util
import logging
import json
import time
from datetime import datetime
from pathlib import Path
from uuid import UUID
from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from . import VERSION, discovery
from .cloud_binding import (
    LegacyBindingError,
    PS5_CLOUD_CAPABILITY,
    legacy_entries,
    remove_legacy_entry,
    validate_cloud_binding,
)
from .config import AgentConfig
from .gamepad import GamepadUnavailable
from .links import ChiakiLink, DirectLink, LinkError, PsnLink
from .runtime import ConsoleRuntime, Deps, Target, target_from
from .identity import CAPABILITY, IdentityError
from .psn_routes import create_psn_router
from .webrtc import WebRtcHub, WebRtcUnavailable
from .operational_lease import LeaseGuard, LeaseRejected, CAPABILITY as LEASE_CAPABILITY
from .preparation_receipts import PreparationReceipts, ReceiptRejected
from .lease_renewal import refresh_once, RENEW_INTERVAL_SECONDS
from .cleanup_retention import CleanupRetention

log = logging.getLogger('consoleagent')
CONTROL_LOG_ROOT = Path(__file__).resolve().parents[1] / 'logs'
CLOSE_WARNING = 'A conexão não encerrou a tempo.'
SLOW_CLOSE_WARNING = 'A conexão demorou a encerrar.'


def _result(ok: bool, message: str, state: str | None = None, data: dict | None = None) -> dict:
    return {'ok': ok, 'simulated': False, 'message': message, 'state': state, 'data': data or {}}


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={'code': code, 'message': message})


def _has(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


DIRECT_METHODS = {'remote_play_direct', 'remote_play_native'}
# Contrato anunciado independentemente da autorização local do protótipo.
# Deve coincidir com backend/app/services/ps5_psn.py; não habilita operações.
PS5_PSN_CAPABILITY = 'ps5_psn_v1'
_PS5_QUALITY_KBPS = {'very_high': 15000, 'high': 10000, 'medium': 6000, 'low': 3000}


def configured_ps5_video_quality(cfg: AgentConfig, experiment=None, *, n8_lab=False) -> dict:
    """Descreve a qualidade configurada (console -> agente e agente -> jogador) sem iniciar sessão."""
    if cfg.ps5_psn_1080p_enabled is True:
        req = {'resolution': '1080p', 'fps': 30, 'quality': 'very_high', 'bitrate_kbps': 15000, 'codec': 'H.264'}
    else:
        quality = 'high' if cfg.ps5_psn_720p_high_enabled is True else 'medium'
        req = {
            'resolution': '720p',
            'fps': 60 if cfg.ps5_psn_fps60_enabled is True else 30,
            'quality': quality,
            'bitrate_kbps': _PS5_QUALITY_KBPS[quality],
            'codec': 'H.264',
        }
    ps5_1080p = cfg.ps5_psn_1080p_enabled is True
    h264_60 = bool(cfg.prefer_h264 and (cfg.video_h264_hardware in ('nvenc', 'qsv') or bool(cfg.video_h264_preset)))
    passthrough = bool(cfg.experimental_h264_passthrough and not ps5_1080p)
    if passthrough:
        codec, encoder = 'H.264', 'passthrough'
    elif ps5_1080p:
        codec = 'H.264' if cfg.prefer_h264 else 'VP8'
        encoder = 'libx264' if cfg.prefer_h264 else 'libvpx'
    elif req['fps'] == 60 and not h264_60:
        codec, encoder = 'VP8', 'libvpx'
    elif cfg.prefer_h264:
        codec = 'H.264'
        if cfg.video_h264_hardware == 'nvenc':
            encoder = 'h264_nvenc'
        elif cfg.video_h264_hardware == 'qsv':
            encoder = 'h264_qsv'
        else:
            encoder = 'libx264'
    else:
        codec, encoder = 'VP8', 'libvpx'
    configured = {
        'console_request': req,
        'player_webrtc': {
            'codec': codec,
            'encoder': encoder,
            'hardware': cfg.video_h264_hardware,
            'preset': cfg.video_h264_preset,
            'prefer_h264': bool(cfg.prefer_h264),
            'passthrough': passthrough,
            'fps_adaptive': bool(cfg.video_fps_adaptive_enabled),
            'agent_max_kbps': int(cfg.video_max_kbps),
        },
    }
    if experiment is not None and experiment.enabled:
        if experiment.source_resolution == '1080p':
            configured['console_request'] = {'resolution':'1080p','fps':30,'quality':'very_high',
                                             'bitrate_kbps':15000,'codec':'H.264'}
        player = configured['player_webrtc']
        player.update(codec='H.264',encoder='passthrough' if experiment.mode == 'passthrough' else 'h264_nvenc',
                      hardware='nvenc',preset=experiment.preset,prefer_h264=True,
                      passthrough=experiment.mode == 'passthrough',
                      agent_max_kbps=experiment.ceiling(configured['console_request']['fps'],
                          1920 if configured['console_request']['resolution'] == '1080p' else 1280),
                      quality_experiment=True,profile=experiment.profile,
                      vbv_seconds=experiment.vbv_seconds,spatial_aq=experiment.spatial_aq,
                      stabilize_remb=experiment.stabilize_remb,
                      direct_floor_kbps=experiment.direct_floor_kbps)
        if n8_lab is True and experiment.profile == 'main':
            configured['console_request'] = {
                'resolution': '1080p' if experiment.source_resolution == '1080p' else '720p',
                'fps': 30, 'quality': 'high', 'bitrate_kbps': 10000, 'codec': 'H.264'}
            player['agent_max_kbps'] = min(10000, experiment.max_kbps)
    return configured


def apply_video_60fps(hub, body: dict) -> None:
    """Card 449: parâmetro do painel nas chamadas autenticadas da API; API antiga não envia a chave."""
    if 'video_60fps' in body:
        hub.set_video_60fps(body['video_60fps'] is True)


def create_app(cfg: AgentConfig, discover_fn: Callable = discovery.discover, deps: Deps | None = None) -> FastAPI:
    """deps: dublês para testes (todos os consoles usam o mesmo link). Sem deps, cada console ganha o seu link:
    Remote Play direto (método remote_play_direct) ou chiaki-ng (demais)."""
    app = FastAPI(title='LocaPlay ConsoleAgent', version=VERSION, docs_url=None, redoc_url=None)

    @app.exception_handler(IdentityError)
    async def identity_error(request, exc):
        return _error(409, 'identity_rejected', str(exc))
    expected = f'Bearer {cfg.api_to_agent_token}'.encode()
    runtimes: dict[str, ConsoleRuntime] = {}
    physical_runtimes: dict[str, ConsoleRuntime] = {}
    kinds: dict[str, str] = {}
    runtime_lock = threading.RLock()
    console_flag_warnings = set()
    lease_guard = LeaseGuard()
    preparation_receipts = PreparationReceipts(lease_guard.root / 'unleased-preparations')
    app.state.preparation_receipts = preparation_receipts
    unleased_started = set()
    # Cada comando/watcher mantém referência forte durante posse e espera.
    lease_commands = weakref.WeakValueDictionary()
    def lease_command_lock(console_id):
        return lease_commands.setdefault(console_id, asyncio.Lock())
    lease_tasks = {}
    cleanup_retention = CleanupRetention()
    app.state.operational_leases = lease_guard
    def report_retention(console_id, stage, started):
        # Card 420: diagnóstico apenas; uma falha aqui não pode alterar a limpeza.
        try:
            grant = lease_guard.snapshot(console_id)
            if grant is None:
                return
            r = runtimes.get(console_id)
            job = r.job if r else None
            aliases = {console_id, *(a for a, current in list(runtimes.items()) if current is r and r)}
            cleanup_retention.report(console_id, grant['generation'], stage, dict(
                concessao='viva' if lease_guard.live(console_id) else 'expirada',
                sessao_ativa=bool(r and r.session_id), transmitindo=bool(r and r.streaming),
                trabalho_vivo=bool(job and job.thread and job.thread.is_alive()),
                **hub.cleanup_state(aliases)), started)
        except Exception:
            log.debug('Diagnóstico da limpeza retida indisponível.', exc_info=True)
    def detach_lease(grant):
        r = runtimes.get(grant['console_id'])
        if r is not None:
            r.operational_lease_valid = None
    lease_guard.on_finish = detach_lease
    if cfg.control_trace_enabled:
        # F0.3: os pontos de coleta já leem CONTROL_TRACE_ENABLED; a flag só a liga (padrão desligado).
        # ATENÇÃO: grava os.environ (global do processo, vale para todos os consoles); nunca é desligada aqui.
        import os
        os.environ['CONTROL_TRACE_ENABLED'] = 'true'
        os.environ['CONTROL_TRACE_SECONDS'] = str(cfg.control_trace_seconds)
    admission = AdmissionGate()
    app.state.admission = admission
    app.add_middleware(AdmissionMiddleware, gate=admission)
    hub = WebRtcHub(
        cfg.ice_servers, int(cfg.video_max_width), bool(cfg.stream_audio), int(cfg.video_max_kbps),
        android_disable_n12_auto_video=cfg.android_disable_n12_auto_video,
        experimental_h264_passthrough=cfg.experimental_h264_passthrough,
        video_h264_passthrough_tolerant_enabled=cfg.video_h264_passthrough_tolerant_enabled,
        video_h264_passthrough_low_seconds=cfg.video_h264_passthrough_low_seconds,
        n8_remb_ramp_enabled=cfg.n8_remb_ramp_enabled,
        n8_remb_grace_seconds=cfg.n8_remb_grace_seconds,
        n8_remb_growth_seconds=cfg.n8_remb_growth_seconds,
        video_h264_preset=cfg.video_h264_preset, prefer_h264=cfg.prefer_h264,
        video_h264_hardware=cfg.video_h264_hardware,
        video_h264_fallback_limit=cfg.video_h264_fallback_limit,
        video_h264_limit_bitrate=cfg.video_h264_limit_bitrate,
        video_diagnostics_enabled=cfg.video_diagnostics_enabled,
        video_frame_driven_enabled=cfg.video_frame_driven_enabled,
        video_fps_adaptive_enabled=cfg.video_fps_adaptive_enabled,
        performance_diagnostics_enabled=cfg.performance_diagnostics_enabled,
        perf_summary_enabled=cfg.perf_summary_enabled, perf_summary_interval_s=cfg.perf_summary_interval_s,
        performance_diagnostics_dir=cfg.performance_diagnostics_dir,
    )
    app.state.webrtc = hub
    from .spectators import SpectatorHub
    spectator_cpu = {'value': None, 'at': 0.0}
    def spectator_cpu_value():
        import time
        return spectator_cpu['value'] if time.monotonic()-spectator_cpu['at'] < 1 else None
    spectator_hub = SpectatorHub(cap=50, cpu=spectator_cpu_value, ice_servers=cfg.ice_servers)
    app.state.spectators = spectator_hub

    @app.on_event('startup')
    async def start_spectator_monitor():
        from .spectators import REVIEW_APPROVED
        if not REVIEW_APPROVED:
            return
        async def sample():
            import psutil
            import time
            from collections import deque
            # Média de 3 s: uma amostra isolada de 250 ms passa de 70% com frequência
            # sem haver sobrecarga e derrubava o espectador no meio da negociação.
            window = deque(maxlen=12)
            psutil.cpu_percent(interval=None)
            while True:
                await asyncio.sleep(.25)
                window.append(psutil.cpu_percent(interval=None))
                spectator_cpu.update(value=sum(window) / len(window), at=time.monotonic())
                if not spectator_hub.healthy():
                    await spectator_hub.stop()
        app.state.spectator_monitor = asyncio.create_task(sample())

    @app.on_event('shutdown')
    async def stop_spectators():
        task = getattr(app.state, 'spectator_monitor', None)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await spectator_hub.stop()

    @app.on_event('shutdown')
    async def stop_n12_monitor():
        from .webrtc import stop_n12_cpu_monitor
        await asyncio.to_thread(stop_n12_cpu_monitor)

    from .probe import DirectProbes
    direct_probes = DirectProbes(cfg.ice_servers)
    app.state.direct_probes = direct_probes

    @app.on_event('shutdown')
    async def stop_direct_probes():
        await direct_probes.close_all()

    @app.post('/v1/direct-probe/{action}')
    async def direct_probe(action: str, request: Request):
        # Card 422: teste de rede antes do pagamento. Sem console, concessão ou peer de vídeo.
        if not hmac.compare_digest((request.headers.get('authorization') or '').encode(), expected):
            return _error(401, 'unauthorized', 'Credencial inválida.')
        if action not in ('offer', 'status'):
            return _error(404, 'not_found', 'Ação desconhecida.')
        try:
            body = await request.json()
            probe_id = str(UUID(body['probe_id']))
            sdp = body['sdp'] if action == 'offer' else ''
            if action == 'offer' and (not isinstance(sdp, str) or not 0 < len(sdp) <= 20000):
                raise ValueError()
        except (ValueError, TypeError, KeyError, AttributeError):
            return _error(422, 'invalid_probe', 'Teste inválido.')
        if action == 'status':
            return _result(True, 'Situação do teste.', data=direct_probes.status(probe_id))
        try:
            answer = await asyncio.wait_for(direct_probes.offer(probe_id, sdp), 10)
        except OverflowError:
            return _error(429, 'probe_busy', 'Muitos testes simultâneos.')
        except Exception as error:
            log.warning('Falha ao montar o teste de conexão direta (%s).', type(error).__name__)
            return _error(503, 'probe_unavailable', 'Teste de conexão indisponível.')
        return _result(True, 'Teste preparado.', data={'sdp': answer})

    @app.post('/v1/spectators/{console_id}/{action}')
    async def spectator_command(console_id: str, action: str, request: Request):
        from .spectators import REVIEW_APPROVED, ExistingVideoSource, lease_seconds
        if not hmac.compare_digest((request.headers.get('authorization') or '').encode(), expected):
            return _error(401, 'unauthorized', 'Credencial inválida.')
        if action not in ('offer', 'renew', 'close'):
            return _error(404, 'not_found', 'Ação desconhecida.')
        try:
            body = await request.json()
            if not isinstance(body, dict) or not isinstance(body.get('target'), dict):
                raise ValueError()
            grant_id = str(UUID(body['grant_id']))
            sid = str(UUID(body['session_id']))
            physical = str(UUID(body['target']['physical_device_id']))
        except (ValueError, TypeError, KeyError):
            return _error(422, 'invalid_spectator', 'Concessão inválida.')
        if action == 'close':
            for binding in tuple(spectator_hub.peers):
                if binding[0] == physical and binding[1] == sid and binding[3] == grant_id:
                    await spectator_hub.close(binding)
            return _result(True, 'Espectador encerrado.', data={})
        if not REVIEW_APPROVED:
            return _error(403, 'privacy_not_proven', 'Transmissão privada aguardando revisão independente.')
        log.info('espectador_comando acao=%s', action)
        try:
            generation = body['generation']
            if type(generation) is not int or generation < 0:
                raise ValueError()
            seconds = lease_seconds(body['lease_ms'])
            binding = (physical, sid, generation, grant_id)
            r = existing_rt(console_id, body)  # Never rt(): cannot start Remote Play.
            if r is None or r.session_id != sid or not r.streaming:
                log.warning('espectador_negado etapa=runtime motivo=sessao_indisponivel')
                raise ValueError()
            # Only the authenticated backend can update this policy, including on
            # renew so restoring protection also cuts an existing unguarded peer.
            r.spectator_requires_screen_guard = body['target'].get('spectator_requires_screen_guard') is not False
            if action == 'renew':
                spectator_hub.renew(binding, seconds)
                return _result(True, 'Espectador renovado.', data={'ok': True})
            source = ExistingVideoSource(r, sid)
            answer = await spectator_hub.answer(binding, body['offer'], source,
                lambda: r.session_id == sid and r.streaming, lease_seconds=seconds)
            return _result(True, 'Espectador conectado.', data={'answer': answer})
        except (ValueError, KeyError, PermissionError) as exc:
            log.warning('espectador_negado acao=%s tipo=%s', action, type(exc).__name__)
            return _error(403, 'spectator_unavailable', 'Modo Espectador indisponível.')
        except Exception as exc:
            log.warning('espectador_falha acao=%s tipo=%s', action, type(exc).__name__)
            return _error(503, 'spectator_unavailable', 'Falha na negociação de espectador.')
    discover = deps.discover if deps else discover_fn

    # Card 468: fechamento preso bloqueia admissões e pede reinício só quando nada estiver em uso.
    def agent_idle():
        for r in {id(r): r for r in list(runtimes.values())}.values():
            job = r.job
            if r.session_id or r.streaming or (job and job.thread and job.thread.is_alive()):
                return False
        stuck = set(hub.stuck())   # a concessão do console preso só espera uma limpeza que não vai terminar
        if any(c not in stuck and lease_guard.live(c) for c in list(lease_guard.slots)):
            return False
        return not hub.peers and not spectator_hub.peers
    vigia = RestartVigia.default() if deps is None else None
    if vigia is not None and vigia.eligible:
        vigia.alert(None)              # processo novo: o alerta anterior não vale mais
    recovery = RestartRecovery(admission, hub.stuck, agent_idle, vigia)
    app.state.restart_recovery = recovery
    hub.on_stuck = recovery.start

    def admitted_video(console_id: str, action: str, body: dict) -> bool:
        """Card 470: com o vídeo preso, só quem já joga neste console pode religar a imagem.

        stream/start continua recusado, então nenhuma sessão nova chega a ser a do console.
        """
        r = runtimes.get(console_id)
        sid = str(body.get('session_id') or '')
        return action == 'stream/webrtc' and bool(sid) and r is not None and r.session_id == sid

    def existing_rt(console_id: str, body: dict) -> ConsoleRuntime | None:
        """Resolve a posse fisica existente sem criar transporte ou reautorizar abertura."""
        with runtime_lock:
            physical_id = (body.get('target') or {}).get('physical_device_id')
            physical_id = str(UUID(str(physical_id))) if physical_id else None
            r = physical_runtimes.get(physical_id) if physical_id else None
            r = r or runtimes.get(console_id)
            if r is not None:
                runtimes[console_id] = r
            return r

    def rt(console_id: str, body: dict, *, reuse_existing: bool = False) -> ConsoleRuntime:
        from .video_quality import resolve_console_flag, validate_console_flags
        with runtime_lock:
            validate_console_flags(cfg, console_id, body, warned=console_flag_warnings)
        method = body.get('method')
        route = (body.get('target') or {}).get('route')
        if method == 'remote_play_native' and route == 'internet_psn':
            kind = 'psn'
        else:
            kind = 'direct' if method in DIRECT_METHODS else 'chiaki' if method else kinds.get(console_id, 'chiaki')
        with runtime_lock:
            physical_id = (body.get('target') or {}).get('physical_device_id')
            physical_id = str(UUID(str(physical_id))) if physical_id else None
            r = physical_runtimes.get(physical_id) if physical_id else None
            r = r or runtimes.get(console_id)
            if r is not None:
                runtimes[console_id] = r
                if physical_id:
                    physical_runtimes[physical_id] = r
            if r is not None and (reuse_existing or deps is not None or kinds.get(console_id) == kind or not method):
                r.operational_lease_valid = lease_guard.validator(console_id)
                return r
            if r is not None:                                     # método do console mudou no painel: troca o link
                game = body.get('game') or {}
                paid_prepare = bool(game.get('reservation_id') and not game.get('force'))
                if r.job is not None and r.job.is_protected() and not paid_prepare:
                    return r  # preserva o preparo pago; start_job responde ocupado
                if not r.disconnect_if_idle():
                    return r  # preserva a sessao ativa; start_job recusa a troca
            quality,quality_key,quality_source = resolve_console_flag(
                cfg, console_id, body, 'video_quality_experiment', with_source=True)
            target = body.get('target')
            target = target if isinstance(target, dict) else {}
            n12 = resolve_console_flag(cfg, console_id, body, 'n12_auto_video')
            n12_active = n12.enabled and kind == 'psn' and target.get('platform_code') == 'PS5'
            if n12_active:
                from .webrtc import start_n12_cpu_monitor
                start_n12_cpu_monitor()
            n8_lab = (kind == 'psn' and target.get('platform_code') == 'PS5'
                      and quality.enabled and quality.profile == 'main'
                      and resolve_console_flag(cfg, console_id, body, 'n8_passthrough_lab_enabled'))
            if kind == 'psn':
                link = PsnLink(experimental_h264_passthrough=(cfg.experimental_h264_passthrough
                               or quality.enabled and quality.mode == 'passthrough' or n12_active),
                               fec_enabled=cfg.remoteplay_fec_enabled,
                               idr_on_loss_enabled=cfg.remoteplay_idr_on_loss_enabled,
                               video_diagnostics_enabled=cfg.video_diagnostics_enabled,
                               native_ctr=cfg.remoteplay_native_ctr, ps5_psn_native_enabled=cfg.ps5_psn_native_enabled,
                               ps5_psn_1080p_enabled=(False if n12_active else (quality.source_resolution == '1080p' if n8_lab else
                                   (cfg.ps5_psn_1080p_enabled or quality.enabled and quality.source_resolution == '1080p'))),
                               ps5_psn_720p_high_enabled=n8_lab or n12_active or cfg.ps5_psn_720p_high_enabled,
                               ps5_psn_fps60_enabled=False if n8_lab else cfg.ps5_psn_fps60_enabled,
                               multiplayer_guest_enabled=getattr(cfg, 'mel0049_guest_enabled', False) is True)
            elif kind == 'direct':
                link = DirectLink(experimental_h264_passthrough=(cfg.experimental_h264_passthrough
                                  or quality.enabled and quality.mode == 'passthrough'),
                                  fec_enabled=cfg.remoteplay_fec_enabled,
                               idr_on_loss_enabled=cfg.remoteplay_idr_on_loss_enabled,
                                  video_diagnostics_enabled=cfg.video_diagnostics_enabled,
                                  native_ctr=cfg.remoteplay_native_ctr)
            else:
                link = ChiakiLink(cfg.chiaki_path, hide_window=cfg.chiaki_hide_window)
            link.video_quality_experiment = quality
            link.n12_auto_video = n12 if n12_active else None
            link.n8_passthrough_lab_enabled = n8_lab
            link.controls_robust_enabled = resolve_console_flag(cfg, console_id, body, 'controls_robust_enabled')
            link.sender_perf_counter_enabled = resolve_console_flag(cfg, console_id, body, 'sender_perf_counter_enabled')
            link.ps5_congestion_feedback = resolve_console_flag(cfg, console_id, body, 'ps5_congestion_feedback')
            link.socket_rcvbuf_bytes = resolve_console_flag(cfg, console_id, body, 'socket_rcvbuf_bytes')
            link.peer_queue_size = resolve_console_flag(cfg, console_id, body, 'peer_queue_size')
            link.video_quality_config_key = quality_key
            link.video_quality_config_source = quality_source
            runtimes[console_id] = ConsoleRuntime(cfg, deps or Deps(link=link, discover=discover_fn))
            runtimes[console_id].operational_lease_valid = lease_guard.validator(console_id)
            if r is not None:                                     # o intervalo é do console, não do método
                runtimes[console_id]._console_busy_until = r._console_busy_until
                runtimes[console_id]._console_busy_code = r._console_busy_code
            if physical_id:
                physical_runtimes[physical_id] = runtimes[console_id]
            if r is not None:
                for physical_alias, existing in list(physical_runtimes.items()):
                    if existing is r:
                        physical_runtimes[physical_alias] = runtimes[console_id]
                for alias, existing in list(runtimes.items()):
                    if existing is r:
                        runtimes[alias] = runtimes[console_id]
                        kinds[alias] = kind
            kinds[console_id] = kind
            return runtimes[console_id]

    app.state.runtimes = runtimes

    @app.get('/')
    def root():
        # Sem dados sensíveis: só para conferir no navegador que o agente está de pé.
        capabilities = [CAPABILITY, PS5_PSN_CAPABILITY, PS5_CLOUD_CAPABILITY, LEASE_CAPABILITY, 'diagnostic_cleanup_v1', 'idle_cleanup_v1', 'preparation_cleanup_v1', 'preparation_cleanup_receipt_v2', 'preparation_cleanup_unleased_v1', 'cloud_suspension_v1', 'media_readiness_v1', 'spectator_turn_v1', 'linked_game_recognition_v1', 'direct_probe_v1', 'preparation_budget_v1', 'preparation_stage_v1']
        if getattr(cfg, 'mel0049_gate_enabled', False) is True:
            capabilities.append('mel0049_gate_v1')
            if getattr(cfg, 'mel0049_guest_enabled', False) is True:
                capabilities.append('mel0049_guest_v1')
        if cfg.screen_guard_enabled:
            capabilities.append('screen_guard')
        if cfg.console_error_guard_enabled:
            capabilities.append('console_error_guard')
        return {'service': 'LocaPlay ConsoleAgent', 'version': VERSION, 'capabilities': capabilities}

    @app.get('/v1/diagnostics/logs')
    async def diagnostics_logs(request: Request):
        if not hmac.compare_digest((request.headers.get('authorization') or '').encode(), expected):
            return _error(401, 'unauthorized', 'Credencial inválida.')
        return {'ok': True, 'files': await run_in_threadpool(recent_logs)}

    @app.get('/v1/cloud-bindings/legacy')
    async def list_legacy_cloud_bindings(request: Request):
        if not hmac.compare_digest((request.headers.get('authorization') or '').encode(), expected):
            return _error(401, 'unauthorized', 'Credencial inválida.')
        entries = await run_in_threadpool(legacy_entries, cfg)
        return {'ok': True, 'entries': entries}

    @app.post('/v1/cloud-bindings/legacy/remove')
    async def remove_legacy_cloud_binding(request: Request):
        if not hmac.compare_digest((request.headers.get('authorization') or '').encode(), expected):
            return _error(401, 'unauthorized', 'Credencial inválida.')
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError()
            key = body.get('key')
            confirm_key = body.get('confirm_key')
            if not isinstance(key, str) or not isinstance(confirm_key, str):
                raise ValueError()
        except (ValueError, TypeError):
            return _error(422, 'invalid_request', 'Informe a chave e a confirmação exata para remover.')
        active_keys: set[str] = set()
        with runtime_lock:
            for alias, runtime in list(runtimes.items()):
                job = runtime.job
                busy = bool(runtime.session_id or (job and (job.is_protected() or job.state == 'running')))
                if busy:
                    active_keys.add(alias)
                    target = getattr(runtime, '_target', None)
                    if target and getattr(target, 'identifier', ''):
                        active_keys.add(target.identifier)
        try:
            return await run_in_threadpool(remove_legacy_entry, cfg, key, confirm_key, active_keys=active_keys)
        except LegacyBindingError as exc:
            return _error(exc.status, exc.code, exc.message)

    @app.post('/v1/cloud-suspensions/{console_id}/{action}')
    async def cloud_suspension(console_id: str, action: str, request: Request):
        # Rota de journal separada dos comandos de transporte/concessão operacional.
        from .cloud_launch import suspension, CloudLaunchError
        if not hmac.compare_digest((request.headers.get('authorization') or '').encode(), expected):
            return _error(401, 'unauthorized', 'Credencial inválida.')
        if action not in ('status', 'release'):
            return _error(404, 'not_found', 'Ação desconhecida.')
        try:
            body = await request.json()
            target = body.get('target') or {}
            if not isinstance(target, dict):
                raise ValueError()
            ident = target.get('console_identifier') or ''
            if not isinstance(ident, str):
                raise ValueError()
            if target.get('ps5_cloud_binding') is not None:
                duid, _ = validate_cloud_binding(console_id, target)
            else:
                entry = cfg.consoles.get(ident.strip()) or cfg.consoles.get(console_id) or {}
                duid = entry.get('ps5_cloud_duid')
            if action == 'release' and not isinstance(body.get('expected'), dict):
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            return _error(422, 'invalid_target', 'Console sem vínculo cloud local válido.')
        if not duid:
            log.info('ps5_cloud_suspensao_sem_vinculo console_id=%s', console_id)
            return _error(422, 'cloud_binding_missing', 'Console PS5 sem vínculo Cloud configurado.')
        try:
            data = await run_in_threadpool(suspension, duid,
                **({'expected': body['expected'], 'request_id': body.get('request_id')} if action == 'release' else {}))
        except CloudLaunchError as exc:
            status = 409 if exc.reason in ('pending', 'suspension_changed') else 502
            return _error(status, exc.reason, 'Não foi possível reconciliar a suspensão local do console.')
        return _result(True, 'Journal consultado.' if action == 'status' else 'Suspensão liberada.', data=data)

    async def execute_command(console_id: str, action: str, request: Request):
        auth = (request.headers.get('authorization') or '').encode()
        if not hmac.compare_digest(auth, expected):
            log.warning('comando recusado: credencial inválida (ação %s)', action)
            return _error(401, 'unauthorized', 'Credencial inválida.')
        if action.startswith('spectator/'):
            # Independent hard gate: backend settings/credentials cannot attest safe frames.
            return _error(403, 'privacy_not_proven', 'Transmissão privada bloqueada: telas não atestadas.')
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        target = body.get('target') or {}
        if not isinstance(target, dict):
            return _error(422, 'invalid_target', 'Destino inválido.')
        if target.get('physical_device_id'):
            try:
                UUID(str(target['physical_device_id']))
            except (ValueError, TypeError, AttributeError):
                return _error(422, 'invalid_target', 'Identidade física inválida.')
        if action in ('console/prepare', 'stream/stop', 'input/revoke', 'disconnect'):
            # Cut this physical source BEFORE preparation can expose account screens.
            physical = str(target.get('physical_device_id') or '')
            for binding in tuple(spectator_hub.peers):
                if binding[0] == physical:
                    await spectator_hub.close(binding)
        if action not in ('input', 'console/prepare', 'connect', 'script/status', 'stream/status', 'preparation/status'):                    # comandos do jogador são muitos: não poluir o log
            log.info('comando %s para console %s', action, console_id)
        sid = str(body.get('session_id') or '')
        settings = body.get('settings') or {}
        if not isinstance(settings, dict):
            return _error(422, 'invalid_target', 'Configuração de destino inválida.')
        ident = target.get('console_identifier') or settings.get('console_identifier') or body.get('console_identifier') or ''
        if not isinstance(ident, str):
            return _error(422, 'invalid_target', 'Destino inválido.')
        entry = cfg.consoles.get(ident.strip()) or cfg.consoles.get(console_id) or {}
        route = target.get('route') or settings.get('network_route') or body.get('route') or 'lan'
        platform = target.get('platform_code') or body.get('platform_code') or entry.get('platform') or 'PS4'
        if (body.get('method') == 'remote_play_native' or platform == 'PS5') and route == 'internet_psn':
            if action != 'health' and platform != 'PS4':
                if action not in ('disconnect', 'stream/stop', 'input/revoke'):
                    if platform != 'PS5' or cfg.ps5_psn_native_enabled is not True:
                        return _error(501, 'psn_transport_pending', 'O transporte nativo via PSN está disponível para PS4.')
                    try:
                        if not target.get('ps5_association'):
                            raise ValueError('Associação backend obrigatória.')
                        target_from(cfg, console_id, body)
                    except ValueError:
                        return _error(422, 'ps5_association_required', 'Destino PS5 PSN sem associação backend válida.')
            if action in ('discover', 'pair', 'connect', 'console/prepare') and not target.get('psn_account_id'):
                return _error(422, 'psn_account_required', 'Vincule uma conta PSN ao PS4 antes de conectar.')
        if target.get('ps5_cloud_binding') is not None:
            try:
                validate_cloud_binding(console_id, target)
            except ValueError:
                return _error(422, 'ps5_cloud_binding_invalid', 'Vínculo Cloud PS5 inválido ou divergente.')
        if action in ('stream/webrtc', 'stream/status'):
            apply_video_60fps(hub, body)
        if action == 'stream/webrtc':
            return await _webrtc(console_id, sid, body.get('offer') or {}, body)
        # As ações podem esperar (capturas de tela, preparação): fora do laço assíncrono do servidor.
        peer = hub.peers.get(console_id) if action == 'disconnect' else None
        stop_context = None
        if action in ('stream/stop', 'disconnect'):
            current = existing_rt(console_id, body)
            job = current.job if current else None
            stop_context = dict(console_id=console_id, slug=job.game_slug if job else '',
                                reservation_id=body.get('reservation_id') or (job.reservation_id if job else ''),
                                session_id=sid)
            event('stop.requested', **stop_context)
        stage_context = None
        if action in ('stream/start', 'stream/stop', 'disconnect'):
            current = existing_rt(console_id, body)
            stage_context = dict(console_id=console_id, session_id=sid,
                                 generation=getattr(current, 'video_generation', None))
            stage_start = time.monotonic()
            stage_result = 'exception'
            event('stream.' + action.replace('/', '_') + '.started', **stage_context)
        context_token = lifecycle_context.set(stage_context) if stage_context is not None else None
        try:
            res = await run_in_threadpool(handle, console_id, action, body)
            if stage_context is not None:
                stage_result = 'ok' if isinstance(res, dict) and res.get('ok') else 'refused'
        except Exception:
            if action not in ('stream/stop', 'disconnect'):
                raise
            log.warning('Falha ao encerrar conexão remota.')
            res = _result(False, 'Não foi possível confirmar o encerramento da conexão remota.', 'error')
        finally:
            if context_token is not None:
                lifecycle_context.reset(context_token)
            if stage_context is not None:
                event('stream.' + action.replace('/', '_') + '.finished', **stage_context,
                      result=stage_result, duration_ms=int((time.monotonic() - stage_start) * 1000))
        close_started = time.monotonic()
        close_result = 'skipped'
        if stage_context is not None:
            event('stream.video_close.started', **stage_context)
        try:
            if action in ('input/revoke', 'stream/stop') and res['ok']:
                await hub.close(console_id, sid or None)          # vídeo acompanha o controle
                close_result = 'ok'
            elif action == 'disconnect' and res['ok'] and peer is not None and hub.peers.get(console_id) is peer:
                await hub.close(console_id)
                close_result = 'ok'
        except Exception:
            close_result = 'exception'
            res = _result(False, 'Fechamento do vídeo pendente; aguarde nova tentativa.', 'error')
        finally:
            if stage_context is not None:
                event('stream.video_close.finished', **stage_context, result=close_result,
                      duration_ms=int((time.monotonic() - close_started) * 1000))
        if action in ('stream/stop', 'disconnect') and res['ok']:
            confirm_started = time.monotonic()
            confirm_result = 'ok'
            event('stream.confirm_close.started', **stage_context)
            try:
                current = existing_rt(console_id, body)
                for alias, runtime in list(runtimes.items()):
                    if runtime is current:
                        await hub.confirm_closed(alias, sid or None)
            except Exception:
                confirm_result = 'exception'
                res = _result(False, 'Fechamento do vídeo pendente; aguarde nova tentativa.', 'error')
            finally:
                event('stream.confirm_close.finished', **stage_context, result=confirm_result,
                      duration_ms=int((time.monotonic() - confirm_started) * 1000))
        if stop_context is not None:
            event('stop.finished', **stop_context, result='ok' if res['ok'] else 'refused')
        return res

    async def _webrtc(console_id: str, sid: str, offer: dict, body: dict):
        r = rt(console_id, body)
        if not sid or sid != r.session_id:
            return _error(403, 'input_revoked', 'Vídeo só para a sessão ativa neste console.')
        if not r.streaming:
            # Console caiu (repouso, rede): dispara a reconexão em segundo plano (acorda + conecta); o navegador tenta de novo.
            existing = getattr(r, '_target', None)
            t = (existing if existing is not None and getattr(existing, 'player_count', 1) == 2
                 and existing.console_id == console_id else target_from(cfg, console_id, body))
            await run_in_threadpool(r.start_job, t, 'connect', None, 0)
            return _result(False, 'O console está reconectando (acordando/conectando). Tente de novo em alguns segundos.', 'connecting')
        if offer.get('type') != 'offer' or not isinstance(offer.get('sdp'), str):
            return _error(400, 'invalid_offer', 'Oferta de vídeo inválida.')
        mk = body.get('video_max_kbps')                       # parâmetro do painel (sobrepõe o config.json)
        offer = {k: offer[k] for k in ('type', 'sdp', 'device_family', 'ice_servers') if k in offer}
        if isinstance(mk, (int, float)) and 500 <= mk <= 20000:
            offer['max_kbps'] = int(mk)
        try:
            options = {}
            generation = r.video_generation
            if getattr(r, 'operational_lease_valid', None):
                lease_valid = r.operational_lease_valid
                options['media_allowed'] = lambda: lease_valid() and r.session_id == sid
            if r.cfg.screen_guard_enabled:
                generation = r.video_generation
                if not r.media_allowed(sid, generation):
                    return _error(403, 'input_revoked', 'Sessão interrompida: refaça o preparo seguro.')
                options['media_allowed'] = lambda: r.media_allowed(sid, generation)
            target = getattr(r, '_target', None)
            name = (getattr(target, 'nickname', '') or getattr(target, 'identifier', '') or '').strip()
            if name:
                options['console_name'] = name[:60]
            policy = body.get('input_policy')
            share_enabled = isinstance(policy, dict) and policy.get('share_button_enabled') is True
            on_input = r.bind_input_channel(sid, share_button_enabled=share_enabled,
                                            generation=generation if options else None)
            # admitted: sid conferido acima contra a sessão ativa; o hub só usa com fechamento preso.
            answer, msg = await hub.answer(console_id, sid, offer, r.link,
                                           on_input=on_input, admitted=True, **options)
            # AUD-008: a sessão pode ter sido revogada durante a negociação; a revogação não achou
            # conexão para fechar porque ela ainda não existia.
            if r.session_id != sid:
                try:
                    await hub.close(console_id, sid)
                except Exception as e:
                    log.warning('Falha ao fechar vídeo de sessão revogada (%s).', type(e).__name__)
                return _error(403, 'input_revoked', 'Vídeo só para a sessão ativa neste console.')
        except WebRtcUnavailable as e:
            log.warning('Falha ao negociar WebRTC: %s', e)
            return _result(False, str(e), 'degraded', {'code': e.code} if getattr(e, 'code', None) else None)
        except Exception as e:  # nunca derrubar o agente por falha de negociação
            log.warning('Falha ao negociar WebRTC (%s).', type(e).__name__, exc_info=True)
            return _result(False, 'Falha ao iniciar o vídeo. Tente novamente.', 'error')
        return _result(True, msg, 'streaming', {'answer': answer})

    def handle(console_id: str, action: str, body: dict):
        if action == 'preparation/status':
            current = existing_rt(console_id, body)
            return _preparation_status(current, body.get('reservation_id'))
        if action == 'disconnect':
            current = existing_rt(console_id, body)
            options = {'idle_only': True} if body.get('idle_only') is True else {}
            if current is not None and not current.disconnect_if_idle(**options):
                return _result(False, 'Há uma sessão de jogo em andamento neste console.', 'streaming')
            return _result(True, 'Conexão com o console encerrada e controle removido.', 'stopped')
        if action == 'discover-lan':
            target = body.get('target')
            platform = target.get('platform_code') if isinstance(target, dict) else None
            if platform not in ('PS4', 'PS5'):
                return _result(False, 'Selecione um console PS4 ou PS5.')
            try:
                found = discover(None, platform, cfg.discovery_timeout_seconds)
            except OSError:
                return _result(False, 'O agente não conseguiu pesquisar na rede local.')
            return _result(True, 'Pesquisa na rede local concluída.', data={
                'devices': [{'address': item.address, 'name': item.host_name or ''} for item in found],
            })
        stopping_ps5 = (action in ('stream/stop', 'input/revoke', 'health') and (body.get('target') or {}).get('platform_code') == 'PS5'
                        and (body.get('target') or {}).get('route') == 'internet_psn')
        if stopping_ps5 or action in ('stream/stop', 'input/revoke'):
            r = existing_rt(console_id, body)
            if r is None:
                if action == 'health':
                    return _result(True, 'Agente online; transporte PS5 PSN não iniciado.')
                return _result(True, 'Conexão já encerrada.', 'stopped')
            t = None  # encerramento usa a posse existente, sem reautorizar novas aberturas
        else:
            t = target_from(cfg, console_id, body)
            r = rt(console_id, body, reuse_existing=bool(action == 'stream/stop'
                   and body.get('preparation_only') and body.get('reservation_id')))
            gate_generation = body.get('multiplayer_gate_generation')
            if gate_generation is not None:
                grant = body.get('operational_lease')
                if (getattr(cfg, 'mel0049_gate_enabled', False) is not True
                        or type(gate_generation) is not int or gate_generation < 0
                        or not isinstance(r.link, PsnLink) or not isinstance(grant, dict)
                        or grant.get('console_id') != console_id
                        or grant.get('multiplayer_gate_generation') != gate_generation
                        or t.platform != 'PS5' or t.route != 'internet_psn'):
                    return _error(409, 'operation_cleanup_pending', 'Trava multiplayer indisponível.')
                from .multiplayer_gate import GateSignals
                with r._lock:
                    current = r.link._multiplayer_gate
                    if current is not None and (current._grant['generation'], current._grant['binding']) == (
                            grant.get('generation'), grant.get('binding')):
                        if current.generation != gate_generation:
                            return _error(409, 'operation_cleanup_pending', 'Geração da trava divergente.')
                    else:
                        if r.link._multiplayer_gate_active or (r.job and r.job.state == 'running'):
                            return _error(409, 'operation_cleanup_pending', 'Trava anterior ainda ocupada.')
                        r.link._multiplayer_gate = GateSignals(cfg.api_url, cfg.agent_token, grant, gate_generation)
        sid = str(body.get('session_id') or '')

        if action in ('connect','console/prepare') and body.get('poll_only') is not True:
            from .video_quality import log_experiment
            log_experiment(console_id,getattr(r.link,'video_quality_experiment',None),
                getattr(r.link,'video_quality_config_key',None),
                getattr(r.link,'video_quality_config_source','none'))

        if action == 'health':
            result = _health(cfg, r)
            if admission.blocked:
                result['message'] = f'{REFUSAL} {result["message"]}'
                result.setdefault('data', {})['restart_pending'] = True
            return result
        if action == 'discover':
            if isinstance(r.link, PsnLink):
                return _job(r.start_job(t, 'connect'))
            return _discover(cfg, body, t, r, discover)
        if action == 'metrics':
            fps = hub.fps(console_id)            # quadros reais enviados ao navegador (medidos), senão ausente
            result = {'metrics': {'fps': fps} if fps is not None else {}}
            if (getattr(cfg, 'ps5_recovery_ai_enabled', False) is True and sid and sid == r.session_id):
                state = r.stream_status().get('ps5_screen_recovery')
                from .ps5_recovery import log_reported_state
                log_reported_state(r, state)
                if state in ('checking', 'reopening', 'failed', 'released', 'confirmed', 'wrong_game'):
                    result['ps5_screen_recovery'] = state
            return result
        if action == 'pair':
            if isinstance(r.link, PsnLink):
                return _job(r.start_job(t, 'connect'))
            ok, msg = r.link.pair(t, str(body.get('code') or ''))
            if ok:
                r._console_busy_until = 0.0
                r._console_busy_code = None
            return _result(ok, msg, 'idle' if ok else 'unavailable')
        if action in ('connect', 'console/prepare'):
            if action == 'connect' and body.get('poll_only') is True:
                return _job(r.job) if r.job else _result(False, 'A tentativa de conexão não está mais disponível.', 'stopped')
            return _job(r.start_job(t, 'prepare' if action == 'console/prepare' else 'connect', body.get('game')))
        if action == 'script/test':
            # Teste do roteiro pelo painel: nunca com jogador no console.
            if r.session_id:
                return _error(409, 'session_active', 'Há uma sessão de jogo em andamento neste console.')
            game = dict(body.get('game') or {})
            game['force'] = True
            return _job(r.start_job(t, 'prepare', game))
        if action == 'script/status':
            return _job(r.job) if r.job else _result(False, 'Nenhum teste de roteiro em andamento.', 'stopped')
        if action == 'screen/snapshot':
            return _snapshot(t, r)
        if action == 'secondscreen/pair':
            from .runtime import Fail, System
            try:
                return _result(True, System(t, discover).pair(str(body.get('pin') or '')), 'idle')
            except Fail as e:
                return _result(False, str(e), 'error')
        if action == 'stream/start':
            if r.session_retired(sid):
                return _error(403, 'input_revoked', 'Esta sessão já foi encerrada.')
            ok, msg = r.start_stream(t, sid, require_media=body.get('require_media') is True,
                                     control_epoch=body.get('control_epoch'))
            return _result(ok, msg, 'streaming' if ok else 'connecting')
        if action == 'stream/status':
            state = r.stream_status()
            if state.get('session_id'):
                episodes = hub.capacity_outages.report(state['session_id'])
                if episodes:
                    state['capacity_outages'] = episodes  # card 449: a API credita o tempo sem vídeo
            message = 'Reabrindo o jogo contratado.' if state['reopening_game'] else (
                'Transmitindo.' if state['streaming'] else 'Console desconectado.')
            return _result(state['streaming'], message,
                           'streaming' if state['streaming'] else 'stopped', state)
        if action == 'input':
            try:
                policy = body.get('input_policy')
                share_enabled = isinstance(policy, dict) and policy.get('share_button_enabled') is True
                r.input(sid, body.get('command') or {}, generation=body.get('generation'),
                        share_button_enabled=share_enabled)
            except PermissionError as e:
                code = 'blocked_command' if 'bloqueado' in str(e) else 'input_revoked'
                return _error(403, code, str(e))
            except (ValueError, TypeError) as e:
                return _error(400, 'invalid_command', str(e))
            except GamepadUnavailable as e:
                return _error(503, 'gamepad_unavailable', str(e))
            except LinkError:
                return _error(503, 'guest_seat_unavailable', 'Segundo assento indisponível; limpeza pendente.')
            return _result(True, '', 'streaming')
        if action == 'input/revoke':
            r.revoke(sid or None, control_epoch=body.get('control_epoch'))
            return _result(True, 'Controle revogado.', 'streaming' if r.streaming else 'stopped')
        if action == 'stream/stop':
            r.retire_session(sid)
            if body.get('preparation_only') and body.get('reservation_id') and not body.get('standby'):
                # O repouso pode estar desabilitado ou haver outra reserva próxima.
                # A limpeza continua obrigatória e nunca revoga a sessão de um jogador.
                ok = r.disconnect_if_idle(body['reservation_id'], preparation_only=True)
                return _result(ok, 'Preparo descartado.' if ok else 'Console ocupado por outro trabalho.',
                               'streaming' if r.streaming else 'stopped', {'standby': False})
            if r.session_id and sid != r.session_id:
                return _result(bool(sid), 'Há outra sessão ativa neste console.', 'streaming')
            if sid and not r.session_id and r.job and r.job.is_protected():
                return _result(True, 'Outro preparo pago está usando o console.', 'connecting', {'standby': False})
            # Sem sessão = limpeza de preparação. APIs antigas não enviam reservation_id.
            preparation_only = not sid
            if preparation_only and r.job and ((r.job.kind != 'prepare' and not r.job.reservation_id) or r.job.panel_test or
                    (body.get('reservation_id') and r.job.reservation_id != str(body['reservation_id']))):
                return _result(False, 'Outro trabalho está usando o console.', 'connecting')
            r.revoke(sid or None)
            if body.get('standby') and (preparation_only or callable(getattr(r.link, 'standby', None))):
                ok, msg = r.standby(body.get('reservation_id'), preparation_only=preparation_only)
                return _result(not r.streaming, msg, 'stopped' if not r.streaming else 'streaming', {'standby': ok})
            # Manter o console acordado não exige manter o Uso remoto aberto.
            if not r.disconnect_if_idle():
                # Recusa por posse de outro trabalho não é falha de encerramento.
                # Falhas reais de _stop_link lançam exceção e retornam ok=False.
                return _result(True, 'Outro trabalho assumiu o console; conexão preservada.',
                               'streaming' if r.streaming else 'connecting', {'standby': False})
            return _result(True, 'Sessão encerrada no console.', 'idle' if r.streaming else 'stopped')
        if action.startswith('test/'):
            with r._lock:
                job = r.job
                if r.session_id or (job and (job.is_protected() or job.state == 'running')):
                    return _result(False, 'Console ocupado por sessão ou preparo pago.', 'streaming')
            # A medição de vídeo/áudio (~2 s) mantém a posse até terminar.
            # Soltar _lock aqui permitiria stream/start assumir durante a medição;
            # _operations sozinho não serializa a aquisição da sessão do jogador.
            with r._operations, r._lock:
                job = r.job
                if r.session_id or (job and (job.is_protected() or job.state == 'running')):
                    return _result(False, 'Console ocupado por sessão ou preparo pago.', 'streaming')
                r._cancel_idle_release()
                released = True
                result = None
                try:
                    busy = '' if r.streaming else r.console_busy_message(t.platform)
                    if busy:
                        return _result(False, busy, 'stopped')
                    if not r.streaming and r.panel_connection_expired:
                        return _result(False, 'A conexão do painel expirou por inatividade; clique em Conectar de novo.', 'stopped')
                    if not r.streaming and r.panel_controls_completed:
                        return _result(False, 'Conexão encerrada após o teste de controles; clique em Conectar para testar de novo.', 'stopped')
                    if action == 'test/video-audio':
                        result = _test_video_audio(r)
                    elif action == 'test/controls':
                        result = _test_controls(cfg, r, t)
                    else:
                        return _error(404, 'unknown_action', f'Ação desconhecida: {action}')
                finally:
                    if r.streaming and r.job is job and not r.session_id:
                        if action == 'test/controls':
                            released = r.release_unowned_connection(job)
                            if released:
                                r.panel_connection_expired = False
                                r.panel_controls_completed = True
                        else:
                            r._schedule_idle_release(job)
                # released: False, True ou a tentativa em que o encerramento concluiu.
                warning = CLOSE_WARNING if not released else SLOW_CLOSE_WARNING if released > 1 else None
                if warning:
                    # O teste já foi medido: a falha ou demora no encerramento vira aviso, nunca o resultado.
                    result['message'] = f'{result.get("message", "")} {warning}'.strip()
                    result.setdefault('data', {})['close_warning'] = True
                return result
        return _error(404, 'unknown_action', f'Ação desconhecida: {action}')

    async def expire_operation(console_id):
        """Falha fechada: cancela trabalho, revoga entrada e fecha mídia/transportes.
        Mesmo com sucesso, mantém a concessão local até recibo ao backend.
        """
        r = runtimes.get(console_id)
        if r is None:
            await hub.confirm_closed(console_id)
            return True
        def stop():
            with r._lock:
                if r.job:
                    r.job.protected = False
                    r.job.cancelled.set()
            r.revoke()
            return r.disconnect_if_idle()
        stopped = await run_in_threadpool(stop)
        for alias, current in list(runtimes.items()):
            if current is r:
                await hub.confirm_closed(alias)
        return stopped is True

    async def watch_lease(console_id, physical_key):
        next_renewal = time.monotonic() + RENEW_INTERVAL_SECONDS
        cleanup_retry_delay = 1
        try:
            while console_id in lease_guard.slots:
                await asyncio.sleep(0.25)
                if time.monotonic() >= next_renewal and lease_guard.live(console_id):
                    next_renewal = time.monotonic() + RENEW_INTERVAL_SECONDS
                    r = runtimes.get(console_id)
                    job = r.job if r else None
                    operation = {
                        'session_id': (r.session_id if r else None) or (job.activation_session or job.reconnect_session if job else None),
                        'reservation_id': job.reservation_id if job and job.reservation_id else None,
                        'job_running': bool(job and job.state == 'running' and not job.cancelled.is_set()),
                    }
                    await refresh_once(cfg, lease_guard, console_id, operation)
                if not lease_guard.live(console_id):
                    retry_cleanup = False
                    started = time.monotonic()
                    async with lease_command_lock(physical_key):
                        if console_id in lease_guard.slots and not lease_guard.live(console_id):
                            try:
                                if await expire_operation(console_id) is True:
                                    # O fence permanece até recibo ao backend.
                                    report_retention(console_id, 'aguardando_pedido_backend', started)
                                    return
                            except Exception:
                                pass
                            report_retention(console_id, 'expiracao_local', started)
                            if cleanup_retry_delay == 1:
                                log.warning('Limpeza de concessão expirada pendente; repetindo com espera crescente (máximo 60s).')
                            retry_cleanup = True
                    if retry_cleanup:
                        # Fora do lock: o backend pode confirmar a limpeza
                        # enquanto aguardamos a próxima tentativa local.
                        await asyncio.sleep(cleanup_retry_delay)
                        cleanup_retry_delay = min(cleanup_retry_delay * 2, 60)
        finally:
            lease_tasks.pop(console_id, None)

    @app.on_event('startup')
    async def start_loop_watchdog():
        if cfg.loop_watchdog_enabled:
            from .loop_watchdog import LoopWatchdog
            app.state.loop_watchdog = LoopWatchdog(cfg.loop_watchdog_dir).start(asyncio.get_running_loop())

    @app.on_event('shutdown')
    async def stop_loop_watchdog():
        watchdog = getattr(app.state, 'loop_watchdog', None)
        if watchdog is not None:
            watchdog.stop()

    @app.on_event('shutdown')
    async def stop_lease_watchers():
        tasks = list(lease_tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        unique_runtimes = {id(runtime): runtime for runtime in list(runtimes.values())}
        for runtime in unique_runtimes.values():
            cancel_idle = getattr(runtime, '_cancel_idle_release', None)
            if callable(cancel_idle):
                cancel_idle()
        # Não liberar locks/ledger sem limpeza; o SO os libera ao sair do processo.

    @app.get('/v1/consoles/{console_id}/video-quality')
    def video_quality(console_id: str, request: Request):
        """Qualidade de vídeo configurada e efetiva (somente leitura; não cria runtime nem toca na sessão)."""
        if not hmac.compare_digest((request.headers.get('authorization') or '').encode(), expected):
            return _error(401, 'unauthorized', 'Credencial inválida.')
        effective = hub.video_quality(console_id)
        from .video_quality import for_console, resolve_console_flag
        runtime = runtimes.get(console_id)
        quality = getattr(getattr(runtime,'link',None),'video_quality_experiment',None)
        quality = quality or for_console(cfg,console_id,{})
        return {
            'ok': True,
            'active_session': effective is not None,
            'configured': configured_ps5_video_quality(cfg, quality, n8_lab=getattr(
                getattr(runtime, 'link', None), 'n8_passthrough_lab_enabled',
                resolve_console_flag(cfg, console_id, {}, 'n8_passthrough_lab_enabled'))),
            'effective': effective,
        }

    @app.get('/v1/consoles/{console_id}/preview.jpg')
    def preview(console_id: str, request: Request):
        """Quadro atual (JPEG pequeno) para o painel do PC. Só lê o que já está sendo recebido: nunca conecta o console."""
        if not hmac.compare_digest((request.headers.get('authorization') or '').encode(), expected):
            return _error(401, 'unauthorized', 'Credencial inválida.')
        with runtime_lock:
            r = runtimes.get(console_id)
        if r is None or not r.streaming:
            return _error(404, 'no_stream', 'Console sem transmissão no momento.')
        from .preview import PreviewUnavailable, jpeg_preview
        try:
            data = jpeg_preview(console_id, r.link.video_frame)
        except PreviewUnavailable as e:
            return _error(404, 'no_frame', str(e))
        except Exception:  # prévia é auxiliar: nunca derruba o agente
            log.warning('Falha ao montar a prévia do console.')
            return _error(500, 'preview_failed', 'Não foi possível montar a imagem.')
        return Response(content=data, media_type='image/jpeg', headers={'Cache-Control': 'no-store'})

    @app.post('/v1/consoles/{console_id}/{action:path}')
    async def command(console_id: str, action: str, request: Request):
        if not hmac.compare_digest((request.headers.get('authorization') or '').encode(), expected):
            log.warning('comando recusado: credencial inválida (ação %s)', action)
            return _error(401, 'unauthorized', 'Credencial inválida.')
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        target = body.get('target') or {}
        if not isinstance(target, dict):
            return _error(422, 'invalid_target', 'Destino inválido.')
        if admission.blocked and is_admission(action, body) and not admitted_video(console_id, action, body):
            log.warning('comando %s recusado: agente aguardando reinício', action)
            return _result(False, REFUSAL, 'unavailable', {'code': 'agent_restart_pending'})
        grant = body.get('operational_lease')
        if grant is None:
            physical = str(target.get('physical_device_id') or console_id)
            # Controle mantém as verificações de sessão no runtime, sem esperar
            # comandos lentos sob a trava de admissão/limpeza do aparelho.
            if action in ('input', 'input/revoke'):
                if body.get('preparation_receipt_scope') is not None:
                    return _error(409, 'preparation_cleanup_pending', 'Escopo inválido para controle.')
                if lease_guard.conflicts(console_id, target.get('physical_device_id')):
                    return _error(409, 'operation_busy', 'Concessão operacional obrigatória para esta operação.')
                return await execute_command(console_id, action, request)
            async with lease_command_lock(physical):
                if lease_guard.conflicts(console_id, target.get('physical_device_id')):
                    return _error(409, 'operation_busy', 'Concessão operacional obrigatória para esta operação.')
                scope = body.get('preparation_receipt_scope')
                is_prepare = action == 'console/prepare'
                is_cleanup = (action == 'stream/stop' and body.get('preparation_only') is True
                              and not body.get('session_id'))
                prepare_started = False
                try:
                    if scope is None:
                        active = preparation_receipts.active(physical) if (is_prepare or is_cleanup) else None
                        if active:
                            game = body.get('game')
                            same_recovery = (is_prepare and isinstance(game, dict)
                                             and active['console_id'] == console_id
                                             and active['reservation_id'] == game.get('reservation_id')
                                             and isinstance(game.get('recovery_session_id'), str)
                                             and bool(game['recovery_session_id']))
                            if not same_recovery:
                                raise ReceiptRejected('Preparo vinculado exige limpeza com escopo.')
                        return await execute_command(console_id, action, request)
                    if not (is_prepare or is_cleanup) or not isinstance(scope, dict) or scope.get('console_id') != console_id:
                        raise ReceiptRejected('Escopo inválido.')
                    reservation_id = ((body.get('game') or {}).get('reservation_id') if is_prepare
                                      else body.get('reservation_id'))
                    if scope.get('reservation_id') != reservation_id:
                        raise ReceiptRejected('Reserva divergente.')
                    token = (physical, scope['console_id'], scope['reservation_id'], scope['attempt'])
                    if is_prepare:
                        preparation_receipts.begin(physical, scope)
                        unleased_started.add(token)
                        prepare_started = True
                        return await execute_command(console_id, action, request)
                    if preparation_receipts.completed(physical, scope):
                        return _result(True, 'Limpeza já confirmada.', 'stopped', {'preparation_cleanup': scope})
                    if body.get('preparation_manual_resolution') is True and token not in unleased_started:
                        current = runtimes.get(console_id)
                        if current and (current.session_id or current.streaming or current.job is not None):
                            raise ReceiptRejected('Console ocupado; resolução manual recusada.')
                        preparation_receipts.resolve_manually(physical, scope)
                        return _result(True, 'Resolução manual registrada.', 'stopped',
                                       {'preparation_manual_resolution': scope})
                    if preparation_receipts.active(physical) != scope or token not in unleased_started:
                        raise ReceiptRejected('Tentativa indisponível para limpeza segura.')
                    result = await execute_command(console_id, action, request)
                    r = runtimes.get(console_id)
                    job = r.job if r else None
                    if (not isinstance(result, dict) or result.get('ok') is not True or
                            (r and (r.session_id or r.streaming or (job and job.thread and job.thread.is_alive())))):
                        return result
                    if r:
                        for alias, current in list(runtimes.items()):
                            if current is r:
                                await hub.confirm_closed(alias)
                    preparation_receipts.confirm(physical, scope)
                    unleased_started.discard(token)
                    result.setdefault('data', {})['preparation_cleanup'] = scope
                    return result
                except (ReceiptRejected, KeyError, TypeError):
                    if is_prepare and not prepare_started and isinstance(scope, dict):
                        try:
                            blocker = preparation_receipts.active(physical)
                        except ReceiptRejected:
                            blocker = None
                        return JSONResponse(status_code=409, content={
                            'code': 'preparation_cleanup_pending',
                            'message': 'Limpeza de preparo pendente. Procure o suporte.',
                            'not_started': True, 'attempt_scope': scope,
                            'blocking_reservation_id': blocker.get('reservation_id') if blocker else None})
                    return _error(409, 'preparation_cleanup_pending', 'Limpeza de preparo pendente.')
        async with lease_command_lock(str(target.get('physical_device_id') or console_id)):
            try:
                if preparation_receipts.active(str(target.get('physical_device_id') or console_id)):
                    raise ReceiptRejected('Preparo sem concessão ainda não foi limpo.')
            except ReceiptRejected:
                return _error(409, 'preparation_cleanup_pending', 'Limpeza de preparo pendente.')
            cleanup = action in ('disconnect', 'stream/stop')
            scoped = (action == 'stream/stop' and body.get('preparation_only') is True
                      and not body.get('session_id')
                      and isinstance(body.get('reservation_id'), str) and bool(body['reservation_id'])
                      and type(body.get('preparation_attempt')) is int and body['preparation_attempt'] > 0)
            preparation = ({'reservation_id': body['reservation_id'], 'attempt': body['preparation_attempt']}
                           if scoped else None)
            try:
                lease_guard._validate(grant)
                if grant['console_id'] != console_id or 'physical:'+str(target.get('physical_device_id')) not in grant['resources']:
                    raise LeaseRejected('Destino divergente da concessão.')
                if cleanup and lease_guard.completed(grant, preparation=preparation):
                    cleanup_retention.delivered(console_id, grant['generation'])
                    return _result(True, 'Limpeza já confirmada.', 'stopped', {'operational_cleanup': {
                        'generation': grant['generation'], 'binding': grant['binding'],
                        **({'preparation': preparation} if preparation else {})}})
                if cleanup and preparation and lease_guard.completed(grant):
                    current = runtimes.get(console_id)
                    if (current is None or current.session_id or current.streaming or current.job is not None):
                        raise LeaseRejected('Não foi possível comprovar o encerramento do preparo.')
                    for alias, runtime in list(runtimes.items()):
                        if runtime is current:
                            await hub.confirm_closed(alias)
                    if not lease_guard.confirm_preparation_after_unscoped_cleanup(grant, preparation):
                        raise LeaseRejected('Recibo anterior pertence a outro escopo.')
                    return _result(True, 'Limpeza já confirmada.', 'stopped', {'operational_cleanup': {
                        'generation': grant['generation'], 'binding': grant['binding'], 'preparation': preparation}})
                if action == 'preparation/status':
                    prior = lease_guard.snapshot(console_id)
                    if (not prior or not lease_guard.live(console_id, grant['generation'])
                            or not 0 < grant['expires_at'] - time.time() <= 65
                            or lease_guard.identity(prior) != lease_guard.identity(grant)):
                        raise LeaseRejected('Concessão operacional vigente necessária.')
                else:
                    lease_guard.accept(grant, cleanup=cleanup)
            except LeaseRejected:
                return _error(409, 'operation_lease_rejected', 'Concessão operacional inválida ou ocupada.')
            diagnostic_cleanup = action == 'disconnect' and body.get('diagnostic_only') is True
            idle_cleanup = action == 'disconnect' and body.get('idle_only') is True
            preparation_cleanup = (action == 'stream/stop' and body.get('preparation_only') is True
                                   and bool(body.get('reservation_id'))
                                   and not body.get('session_id'))
            started = time.monotonic()
            def retained(stage):
                # Recusa de limpeza ociosa com concessão viva é o caminho normal.
                if not (idle_cleanup and lease_guard.live(console_id)):
                    report_retention(console_id, stage, started)
            if console_id not in lease_tasks and not cleanup and action != 'preparation/status':
                lease_tasks[console_id] = asyncio.create_task(
                    watch_lease(console_id, str(target.get('physical_device_id') or console_id)))
            if cleanup:
                existing_rt(console_id, body)
            if cleanup and not diagnostic_cleanup and not idle_cleanup and not preparation_cleanup and not lease_guard.live(console_id):
                try:
                    await expire_operation(console_id)
                except Exception:
                    retained('expiracao_local')
                    return _result(False, 'Limpeza da concessão pendente.', 'error')
            result = await execute_command(console_id, action, request)
            if cleanup and isinstance(result, dict) and result.get('ok') is True:
                r = existing_rt(console_id, body)
                job = r.job if r else None
                confirmed = not r or (not r.session_id and not r.streaming
                                       and not (job and job.thread and job.thread.is_alive()))
                if confirmed:
                    try:
                        for alias, current in list(runtimes.items()):
                            if current is r:
                                await hub.confirm_closed(alias)
                    except Exception:
                        retained('video')
                        return _result(False, 'Fechamento do vídeo pendente; aguarde nova tentativa.', 'error')
                    if lease_guard.finish(grant, confirmed=True, preparation=preparation):
                        cleanup_retention.delivered(console_id, grant['generation'])
                        result.setdefault('data', {})['operational_cleanup'] = {
                            'generation': grant['generation'], 'binding': grant['binding'],
                            **({'preparation': preparation} if preparation else {})}
                    else:
                        retained('liberacao')
                else:
                    retained('posse')
            elif cleanup:
                retained('comando')
            return result

    app.include_router(create_psn_router(cfg.api_to_agent_token, discover=discover))
    return app


# ---------------------------------------------------------------- ações
def _health(cfg: AgentConfig, r: ConsoleRuntime) -> dict:
    link = r.link
    direct = DirectLink()
    direct_ok = direct.available
    chiaki_ok = ChiakiLink(cfg.chiaki_path).available
    mode = 'Remote Play pela PSN' if isinstance(link, PsnLink) else ('Remote Play direto' if link.kind == 'direct' else 'chiaki-ng')
    parts = [f'ConsoleAgent {VERSION} online',
             f'modo deste console: {mode}',
             'Remote Play direto: ' + ('disponível' if direct_ok else direct.unavailable_reason),
             'chiaki-ng encontrado' if chiaki_ok else f'chiaki-ng NÃO encontrado em {cfg.chiaki_path}',
             'vídeo no navegador: ' + ('ok' if _has('aiortc') else 'aiortc NÃO instalado')]
    if link.kind == 'chiaki':
        parts += ['controle virtual: ' + ('vgamepad instalado' if _has('vgamepad') else 'vgamepad NÃO instalado'),
                  'medição de áudio: ' + ('ok' if _has('pycaw') else 'pycaw NÃO instalado')]
    if not cfg.consoles:
        parts.append('nenhum console em "consoles" no config.json')
    j = r.job
    if j:   # andamento da última conexão/preparação (diagnóstico sem disparar nova conexão)
        parts.append(f'última conexão: {j.state} há {int(time.monotonic() - j.started)}s — {j.step}'
                     + (f': {j.message}' if j.message else ''))
    return _result(True, '. '.join(parts) + '.', 'streaming' if r.streaming else None,
                   {'agent_version': VERSION, 'remote_connected': bool(link.running),
                    'mode': link.kind, 'direct_available': direct_ok, 'chiaki_found': chiaki_ok,
                    'vgamepad': _has('vgamepad'), 'aiortc': _has('aiortc'), 'pycaw': _has('pycaw'),
                    'consoles_configured': sorted(cfg.consoles)})


def _preparation_status(runtime, reservation_id) -> dict:
    """Somente uma etapa do trabalho pago atual, sem criar ou alterar trabalho."""
    if runtime is None or not isinstance(reservation_id, str) or not reservation_id:
        return _result(True, '', data={})
    with runtime._lock:
        j = runtime.job
        if (not j or j.kind != 'prepare' or j.reservation_id != reservation_id
                or j.panel_test or j.state != 'running' or j.cancelled.is_set()
                or j.reconnect_session or j.activation_session):
            return _result(True, '', data={})
        stage = j.preparation_stage
        allowed = ('device_validated', 'session_created',
                   'console_join', 'control_ack', 'media_video')
        return _result(True, '', data={'stage': stage} if stage in allowed else {})


def _job(j) -> dict:
    if j.state == 'ok':
        return _result(True, j.message, 'streaming', {'step': j.step, **(j.data or {})})
    if j.state == 'failed':
        return _result(False, j.message, 'error', {'step': j.step, **(j.data or {})})
    secs = int(time.monotonic() - j.started)
    detail = j.message if j.step in ('conectando ao console: aguardando a liberação da sessão anterior',
                                     'aguardando nova tentativa de conexão') else j.step
    return _result(False, f'Em andamento ({secs}s): {detail}…', 'connecting',
                   {'step': j.step, 'running': True, 'previous_error': j.previous_error})


def _snapshot(t, r: ConsoleRuntime) -> dict:
    """Imagem atual do console (tons de cinza, PNG) e o texto lido nela, para montar o roteiro no painel."""
    if not r.streaming:
        if r.session_id is None:
            r.start_job(t, 'connect', None, 0)                   # conecta em segundo plano; o painel tenta de novo
        return _result(False, 'Conectando ao console para capturar a tela. Tente de novo em alguns segundos.', 'connecting')
    f = r.link.frame()
    if f.image is None:
        return _result(False, f'Sem imagem do console: {f.message}', 'degraded')
    from .vision import VisionUnavailable, png_base64, read_text
    try:
        lines, ocr = read_text(f.image), None
    except VisionUnavailable as e:
        lines, ocr = [], str(e)
    except Exception as e:  # OCR é auxiliar: a captura vale mesmo sem ele
        lines, ocr = [], f'Falha na leitura de texto: {e}'
    running = None
    try:                                             # jogo aberto segundo o próprio console (só na rede local)
        from .runtime import System
        code, name = System(t).running_app()
        running = {'title_id': code, 'name': name}
    except Exception:
        pass
    return _result(True, f.message, 'streaming', {'png': png_base64(f.image), 'width': f.image.width,
                                                  'height': f.image.height, 'text': lines, 'ocr_error': ocr,
                                                  'running_app': running})


def _test_video_audio(r: ConsoleRuntime) -> dict:
    if not r.streaming:
        return _result(False, 'Console não conectado: use "Conectar" (ou aguarde a preparação) antes do teste.', 'stopped')
    a = r.link.frame()
    time.sleep(0.6)
    b = r.link.frame()
    mv = None
    if a.ok and b.ok:
        from .media import motion
        mv = motion(a, b)
    peak, amsg = r.link.audio_peak(1.5)
    video_ok = a.ok and b.ok
    audio_ok = peak is not None and peak > 0.001
    msg = 'Imagem: ' + (b.message if b.ok else a.message if not a.ok else b.message)
    if mv is not None:
        msg += f' Movimento entre capturas: {mv} ({"imagem em movimento" if mv > 0.5 else "imagem parada"}).'
    msg += f' Áudio: {amsg}'
    if video_ok and not audio_ok:
        msg += ' O teste só passa com som real: deixe o console numa tela com música/efeitos e teste de novo.'
    # Aprovado somente com imagem E áudio medidos de verdade (a API marca os dois como validados).
    return _result(video_ok and audio_ok, msg, 'streaming' if video_ok else 'degraded',
                   {'video': b.to_dict(), 'motion': mv, 'audio_peak': peak, 'video_ok': video_ok, 'audio_ok': audio_ok})


PS4_CONTROL_CHANGE_FLOOR = 3.0
PS5_CONTROL_CHANGE_FLOOR = 0.5
CONTROL_RETURN_MAX_RATIO = 0.25
CONTROL_TEST_MOVE_BUDGET_SECONDS = 20.0  # a API espera 45 s pelo teste inteiro


def _test_controls(cfg: AgentConfig, r: ConsoleRuntime, target: Target | None = None) -> dict:
    if not r.streaming:
        return _result(False, 'Console não conectado: use "Conectar" antes do teste de controles.', 'stopped')
    if r.session_id:
        return _result(False, 'Há um jogador usando o console agora: teste bloqueado para não interferir.', 'streaming')
    try:
        pad = r.ensure_pad()
    except GamepadUnavailable as e:
        return _result(False, str(e), 'degraded')
    from .media import motion
    from .vision import PS5_CONTROL_REGION, asks_ps_button_lines, read_text

    # PS4: fileira e título. PS5: somente título (ícones animam em repouso).
    # A barra superior (perfil/relógio) e o feed inferior não são prova de controle.
    connected = getattr(r, '_target', None)
    effective_target = target or connected
    platform = getattr(effective_target, 'platform', 'PS4')
    route = getattr(effective_target, 'route', '')
    can_dismiss_ps_prompt = (
        platform == 'PS5'
        and route == 'internet_psn'
        and not r.session_id
        and getattr(r.link, 'kind', '') != 'chiaki'
    )
    ps_prompt_sent = False
    region = PS5_CONTROL_REGION if platform == 'PS5' else (0.04, 0.20, 0.98, 0.60)
    change_floor = PS5_CONTROL_CHANGE_FLOOR if platform == 'PS5' else PS4_CONTROL_CHANGE_FLOOR
    data = {'control_result': 'inconclusive', 'observed_profile': None,
            'profile_ocr_error': None, 'region': region, 'samples': []}
    if platform == 'PS5':
        guidance = (' Deixe o PS5 na tela inicial, com "Biblioteca de jogos" selecionada, '
                    'não mexa no controle físico e teste novamente.')
    else:
        guidance = (f' Deixe o {platform} em uma tela onde a seleção possa ir e voltar, '
                    'não mexa no controle físico e teste novamente.')
    no_title = ('a tela está escura, esmaecida, clara demais ou sem o título de um item selecionado, '
                'por isso não dá para medir o movimento.')

    def inconclusive(reason):
        return _result(False, 'Controle inconclusivo: ' + reason + guidance, 'streaming', data)

    def asks_ps_button(capture) -> bool:
        if capture is None or capture.image is None:
            return False
        try:
            return asks_ps_button_lines(read_text(capture.image))
        except Exception:
            return False

    def try_dismiss_ps_prompt() -> bool:
        nonlocal ps_prompt_sent
        if ps_prompt_sent or not can_dismiss_ps_prompt or not r.claim_ps_prompt():
            return False
        ps_prompt_sent = True
        pad.press('ps', 0.15)
        time.sleep(1.5)
        return True

    if platform not in ('PS4', 'PS5') or (connected and connected.platform != platform):
        return inconclusive('a plataforma conectada não corresponde ao teste.')

    def save_evidence(captures_by_filename, info):
        # Evidência auxiliar: nunca altera a medição, os comandos ou a resposta.
        # Mesmas coordenadas inteiras de media.motion; nunca persistir o quadro inteiro.
        try:
            left, top, right, bottom = region
            crops = {}
            for filename, capture in captures_by_filename:
                if capture is None or capture.image is None:
                    continue
                w, h = capture.image.size
                crops[filename] = capture.image.crop((int(left * w), int(top * h),
                                                      int(right * w), int(bottom * h)))
            folder = CONTROL_LOG_ROOT / datetime.now().strftime('control-%Y%m%d-%H%M%S')
            folder.mkdir(parents=True, exist_ok=False)
            for filename, crop in crops.items():
                crop.save(folder / f'{filename}.png', format='PNG')
            (folder / 'info.json').write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding='utf-8')
        except Exception:
            pass  # Disco indisponível não pode mudar o diagnóstico.

    btn = (cfg.control_test_button or '').strip().lower()
    back = {'dpad_left': 'dpad_right', 'dpad_right': 'dpad_left'}.get(btn)
    data['button'] = btn

    def save_failure_evidence(captures, *, noise=None, changed=None, returned=None,
                              failed_conditions=(), extra=None):
        info = {
            'noise': noise,
            'changed': changed,
            'returned': returned,
            'failed_conditions': list(failed_conditions),
            'platform': platform,
            'button': btn,
            'region': region,
        }
        if extra:
            info.update(extra)
        save_evidence(captures, info)

    before = idle = after = restored = None
    noise = changed = returned = None

    def measure(first, second):
        if platform == 'PS5':
            return motion(first, second, region, light_text=True, strokes=True)
        return motion(first, second, region, edges=True)

    def tap(button):
        pad.press(button, 0.15)
        time.sleep(0.9)

    def look(previous, threshold):
        """Captura e mede; sem mudança, olha mais uma vez (tela atrasada) antes de concluir."""
        for attempt in range(2):
            capture = r.link.frame()
            step = measure(previous, capture) if capture.ok and capture.image is not None else None
            if step is None or step > threshold or attempt:
                break
            time.sleep(0.9)
        return capture, step

    def ps5_move(ref, threshold):
        """Até 2 apertos para um lado e a volta do que andou; na ponta, tenta o outro lado.

        Aperto sem prova (não detectado ou captura falha) é desfeito na hora com um oposto.
        Se o oposto mudou a tela, o aperto não tinha andado e a posição é compensada.
        """
        nonlocal after, changed, prompted
        moved = 0
        for direction, opposite in ((btn, back), (back, btn)):
            moved, blind = 0, False
            unproven = None  # imagem anterior ao aperto ainda sem prova de que andou
            previous = ref
            try:
                for _ in range(2):
                    if time.monotonic() >= move_deadline:
                        break
                    unproven = previous
                    tap(direction)
                    capture, step = look(previous, threshold)
                    if step is None:
                        after, changed, blind = capture, None, True
                        prompted = prompted or asks_ps_button(capture)  # o aviso cobre o título
                        break
                    if previous is ref or step > threshold:
                        total = step if previous is ref else measure(ref, capture)
                        if total is not None and (changed is None or total > changed):
                            after, changed = capture, total
                    if asks_ps_button(capture):
                        after, prompted = capture, True
                        break
                    if step <= threshold:
                        break
                    moved += 1
                    previous, unproven = capture, None
            finally:
                returns = moved
                if unproven is not None:
                    if prompted:
                        returns += 1  # aviso por cima da tela: não há como conferir
                    else:
                        tap(opposite)
                        try:
                            _, undone = look(unproven, threshold)
                        except Exception:
                            undone = None
                        if undone is not None and undone > threshold:
                            returns -= 1  # o oposto andou sozinho: o aperto não tinha andado
                if returns < 0:
                    tap(direction)
                for _ in range(returns):
                    tap(opposite)
            if moved or blind or prompted:
                break
        return moved

    try:
        before = r.link.frame()
        if before.image is not None and platform == 'PS4':
            w, h = before.image.size
            try:
                # Recorte do nome do usuário na barra superior, sem o relógio.
                data['observed_profile'] = ' '.join(read_text(before.image.crop(
                    (int(w * 0.30), int(h * 0.02), int(w * 0.75), int(h * 0.16))))).strip() or None
            except Exception as exc:
                data['profile_ocr_error'] = str(exc)
        if not back:
            return inconclusive('configure "control_test_button" como "dpad_right" ou "dpad_left" '
                                '(somente deslocamentos horizontais reversíveis).')
        if not before.ok or before.image is None:
            save_failure_evidence([('antes', before)], failed_conditions=['captura'])
            return inconclusive('não foi possível capturar a imagem inicial da tela.')
        if asks_ps_button(before):
            if try_dismiss_ps_prompt():
                before = r.link.frame()
                if not before.ok or before.image is None:
                    save_failure_evidence([('antes', before)], failed_conditions=['captura'])
                    return inconclusive('não foi possível capturar a imagem inicial da tela.')
            if asks_ps_button(before):
                save_failure_evidence([('antes', before)], failed_conditions=['botao_ps'])
                return inconclusive('a tela está pedindo para pressionar o botão PS para assumir o controle.')

        # Teto para novos apertos: o teste segura a trava do console (as voltas sempre saem).
        move_deadline = time.monotonic() + CONTROL_TEST_MOVE_BUDGET_SECONDS
        while True:
            time.sleep(0.9)
            idle = r.link.frame()
            noise = measure(before, idle) if idle.ok and idle.image is not None else None
            if not idle.ok or idle.image is None or noise is None:
                data['idle_motion'] = noise
                log.warning('teste de controle inconclusivo antes do comando (%s): noise=%s idle_ok=%s',
                            platform, noise, bool(idle.ok))
                untitled = platform == 'PS5' and idle.ok and idle.image is not None
                save_failure_evidence([('antes', before), ('repouso', idle)], noise=noise,
                                      failed_conditions=['sem_titulo' if untitled else 'captura'])
                return inconclusive(no_title if untitled else 'não foi possível capturar a imagem de repouso.')

            ref = idle
            retry_after_ps = False
            for _ in range(1 if platform == 'PS5' else 2):
                after = restored = None
                changed = returned = None
                steps, prompted = None, False
                if platform == 'PS5':
                    steps = ps5_move(ref, max(change_floor, noise * 3))
                else:
                    try:
                        # Mesmo se captura falhar, o comando oposto é enviado no finally.
                        pad.press(btn, 0.15)
                        time.sleep(0.9)
                        after = r.link.frame()
                        changed = measure(ref, after) if after.ok and after.image is not None else None
                    finally:
                        pad.press(back, 0.15)
                        time.sleep(0.9)
                restored = r.link.frame()
                returned = measure(ref, restored) if restored.ok and restored.image is not None else None
                sample = {'idle_motion': noise, 'button_motion': changed, 'return_motion': returned}
                data['samples'].append(sample)
                moved_ok = (after.ok and after.image is not None
                            and changed is not None and changed > max(change_floor, noise * 3))
                return_ok = (restored.ok and restored.image is not None
                             and returned is not None and changed is not None
                             and returned <= changed * CONTROL_RETURN_MAX_RATIO)
                if platform == 'PS5':
                    sample['steps'] = steps
                    sample['return_motion_method'] = 'light_text_thin_strokes'
                    sample['return_recaptures'] = 0
                    deadline = time.monotonic() + 3.0
                    # Apenas observar o redesenho da tela; nunca reenviar comandos.
                    for _ in range(6):
                        if return_ok or not restored.ok or restored.image is None or changed is None:
                            break
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        time.sleep(min(0.5, remaining))
                        sample['return_recaptures'] += 1
                        restored = r.link.frame()
                        returned = measure(ref, restored) if restored.ok and restored.image is not None else None
                        sample['return_motion'] = returned
                        return_ok = (restored.ok and restored.image is not None
                                     and returned is not None
                                     and returned <= changed * CONTROL_RETURN_MAX_RATIO)

                if prompted or asks_ps_button(after) or asks_ps_button(restored):
                    if asks_ps_button(restored) and try_dismiss_ps_prompt():
                        recheck = r.link.frame()
                        if not recheck.ok or recheck.image is None:
                            save_failure_evidence([('antes', ref), ('depois', after), ('volta', recheck)],
                                                  noise=noise, changed=changed, returned=returned,
                                                  failed_conditions=['captura'])
                            return inconclusive('não foi possível capturar a imagem inicial da tela.')
                        if not asks_ps_button(recheck):
                            before = recheck
                            data['samples'].clear()
                            retry_after_ps = True
                            break
                        restored = recheck
                    save_failure_evidence([('antes', ref), ('depois', after), ('volta', restored)],
                                          noise=noise, changed=changed, returned=returned,
                                          failed_conditions=['botao_ps'])
                    return inconclusive('a tela está pedindo para pressionar o botão PS para assumir o controle.')

                if not moved_ok or not return_ok:
                    failed = []
                    if not after.ok or after.image is None or changed is None:
                        failed.append('captura_depois')
                    elif changed <= max(change_floor, noise * 3):
                        failed.append('sem_mudanca')
                    if not restored.ok or restored.image is None or returned is None:
                        failed.append('captura_volta')
                    elif changed is not None and returned > changed * CONTROL_RETURN_MAX_RATIO:
                        failed.append('nao_voltou')
                    extra = ({'return_motion_method': sample['return_motion_method'], 'steps': steps}
                             if platform == 'PS5' else None)
                    save_failure_evidence([('antes_repouso', before), ('antes', ref), ('depois', after),
                                           ('volta', restored)],
                                          noise=noise, changed=changed, returned=returned,
                                          failed_conditions=failed, extra=extra)
                    if 'captura_depois' in failed or 'captura_volta' in failed:
                        broken = after if 'captura_depois' in failed else restored
                        if platform == 'PS5' and broken is not None and broken.image is not None:
                            return inconclusive(no_title)
                        return inconclusive('não foi possível capturar ou medir o movimento na tela.')
                    if 'sem_mudanca' in failed:
                        return inconclusive('não foi detectada mudança suficiente na imagem após o comando.')
                    return inconclusive('a imagem não retornou ao estado inicial após o comando contrário '
                                        '(a seleção pode ter ficado em outro item).')

                ref = restored
            if not retry_after_ps:
                break
        data['control_result'] = 'passed'
        repetitions = 'um ciclo' if platform == 'PS5' else 'duas repetições'
        return _result(True, f'Controle aprovado: a imagem mudou e voltou ao ponto inicial em {repetitions}. '
                       'O perfil observado é apenas informativo; este teste não valida a identidade.', 'streaming', data)
    except Exception:
        captures = ([('antes', ref if 'ref' in locals() else before), ('depois', after), ('volta', restored)]
                    if idle is not None else [('antes', before), ('repouso', idle)])
        save_failure_evidence(captures, noise=noise, changed=changed, returned=returned,
                              failed_conditions=['erro'])
        return inconclusive('não foi possível concluir a medição ou confirmar o retorno na imagem.')


def _discover(cfg: AgentConfig, body: dict, t: Target, r: ConsoleRuntime, discover_fn: Callable) -> dict:
    route = t.route
    platform = t.platform
    if route == 'internet_psn':
        reg = r.link.registered(t)
        base = ('Rota PSN: o console não responde à descoberta pela internet (limitação do Remote Play). ')
        if reg:
            return _result(True, base + f'"{t.nickname}" está registrado no chiaki-ng; a conexão será feita pela PSN.', 'idle')
        if reg is None:
            return _result(False, base + 'Não foi possível consultar o chiaki-ng deste PC.', 'unavailable')
        return _result(False, base + f'"{t.nickname}" ainda não está registrado no chiaki-ng deste PC.', 'unavailable')
    host = t.host
    if route == 'internet_port_forward' and not host:
        return _result(False, 'Informe o IP público/DDNS do roteador do console no cadastro.')
    # A descoberta usa sempre a porta padrão (UDP 987 no PS4, 9302 no PS5); a "porta base" do cadastro é a do streaming.
    try:
        found = discover_fn(host, platform, cfg.discovery_timeout_seconds)
    except OSError as e:
        return _result(False, f'Falha de rede ao procurar o console: {e}', 'error')
    where = host or 'rede local (broadcast)'
    if not found:
        hint = ('Confira se o console está ligado ou em repouso com "Permanecer conectado à Internet" ativo, '
                'se o IP está correto e se o firewall do Windows permite o ConsoleAgent.')
        if route == 'internet_port_forward':
            hint = 'Confira o redirecionamento da porta UDP de descoberta (987 no PS4, 9302 no PS5) no roteador do console e se não há CGNAT.'
        return _result(False, f'Nenhum console respondeu em {where}. {hint}', 'unavailable')
    ident = t.identifier.lower()
    chosen = next((c for c in found if ident and (c.host_name or '').lower() == ident), found[0])
    others = [c.to_dict() for c in found if c is not chosen]
    msg = f"{chosen.host_name or 'Console'} ({chosen.host_type or platform}) encontrado em {chosen.address}: {chosen.state}"
    if chosen.system_version:
        msg += f' · sistema {chosen.system_version}'
    if ident and (chosen.host_name or '').lower() != ident:
        msg += f' · ATENÇÃO: nome diferente do cadastrado ("{t.identifier}")'
    return _result(True, msg + '.', 'idle', {'console': chosen.to_dict(), 'others': others})
