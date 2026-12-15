"""Qualidade de vídeo real × configurada para exibição no cadastro do console (Card #353).

Consulta o agente fora da transação de banco, sem criar sessões nem alterar configurações.
"""
from __future__ import annotations

import logging

from ..core import endpoint_http, security
from ..core.db import one, tx
from ..core.errors import not_found
from .settings_store import get_settings

log = logging.getLogger(__name__)

_PS5_DEFAULT_CONSOLE_REQUEST = {
    'resolution': '720p',
    'fps': 30,
    'quality': 'medium',
    'bitrate_kbps': 6000,
    'codec': 'H.264',
}


def is_vp8_codec(codec: str | None) -> bool:
    if not isinstance(codec, str):
        return False
    return 'vp8' in codec.strip().lower()


def is_nvenc_encoder(encoder: str | None) -> bool:
    if not isinstance(encoder, str):
        return False
    low = encoder.strip().lower()
    return 'nvenc' in low


def build_quality_alerts(*, active_session: bool, effective: dict | None, configured: dict | None) -> list[dict]:
    """Gera alertas quando encoder != nvenc ou codec == VP8 (em sessão ativa ou na configuração)."""
    alerts: list[dict] = []
    if active_session and isinstance(effective, dict):
        codec = effective.get('codec')
        encoder = effective.get('encoder')
        if is_vp8_codec(codec):
            alerts.append({
                'code': 'codec_vp8',
                'severity': 'warn',
                'message': 'Sessão ativa transmitindo em VP8 em vez de H.264 — a nitidez cai e o uso de CPU aumenta.',
            })
        if encoder and encoder.lower() != 'passthrough' and not is_nvenc_encoder(encoder):
            alerts.append({
                'code': 'encoder_not_nvenc',
                'severity': 'warn',
                'message': f'Sessão ativa usando encoder "{encoder}" em vez de NVENC (GPU) — verifique a configuração do agente.',
            })
        return alerts

    player_cfg = (configured or {}).get('player_webrtc') if isinstance(configured, dict) else None
    if not isinstance(player_cfg, dict):
        return alerts
    codec = player_cfg.get('codec')
    encoder = player_cfg.get('encoder')
    hardware = player_cfg.get('hardware')
    if is_vp8_codec(codec):
        alerts.append({
            'code': 'codec_vp8_configured',
            'severity': 'warn',
            'message': 'Configuração do agente resulta em codec VP8 (prefer_h264 desligado ou sem suporte H.264 para esta taxa).',
        })
    if encoder and encoder.lower() != 'passthrough' and not is_nvenc_encoder(encoder) and hardware != 'nvenc':
        alerts.append({
            'code': 'encoder_not_nvenc_configured',
            'severity': 'warn',
            'message': f'Agente configurado sem NVENC (encoder previsto: {encoder}). Em reinstalações, confirme video_h264_hardware="nvenc".',
        })
    return alerts


def _fetch_agent_video_quality(endpoint_url: str, token: str, console_id: str) -> dict | None:
    try:
        resp = endpoint_http.request(
            'GET',
            f"{endpoint_url.rstrip('/')}/v1/consoles/{console_id}/video-quality",
            agent=True,
            timeout=3.0,
            headers={'Authorization': f'Bearer {token}'},
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        return data if isinstance(data, dict) and data.get('ok') is True else None
    except Exception:
        log.debug('video_quality_agente_indisponivel console_id=%s', console_id)
        return None


def get_console_video_quality(console_id: str, *, owner_user_id: str | None = None,
                              agent_id_override: str | None = None) -> dict:
    """Retorna a qualidade configurada e (se houver sessão ativa) a qualidade efetiva medida no agente."""
    with tx() as conn:
        row = one(conn, '''
            select c.id, c.owner_user_id, p.code platform_code,
                   cfg.method, cfg.network_route, cfg.resolution, cfg.fps, cfg.codec, cfg.bitrate_kbps,
                   coalesce(%s::uuid, cfg.agent_id, c.owner_onboarding_agent_id) resolved_agent_id
            from consoles c
            join platforms p on p.id = c.platform_id
            left join console_connection_configs cfg on cfg.console_id = c.id
            where c.id = %s and c.deleted_at is null
        ''', (agent_id_override, console_id))
        if not row or (owner_user_id is not None and str(row['owner_user_id']) != str(owner_user_id)):
            raise not_found()
        if owner_user_id is not None and agent_id_override is not None:
            allowed_agent = one(conn, '''
                select coalesce(c.owner_onboarding_agent_id, cfg.agent_id) aid
                from consoles c left join console_connection_configs cfg on cfg.console_id = c.id
                where c.id = %s
            ''', (console_id,))
            if not allowed_agent or str(allowed_agent['aid']) != str(agent_id_override):
                row['resolved_agent_id'] = allowed_agent['aid'] if allowed_agent else None
        panel_settings = get_settings(conn)
        player_max_kbps = int(panel_settings.get('player_video_max_kbps') or 4000)
        active_db = one(conn, "select id, status from game_sessions where console_id=%s and status in ('ready','active')", (console_id,))
        agent_row = None
        if row['resolved_agent_id']:
            agent_row = one(conn, '''
                select id, endpoint_url, outbound_token_enc, is_simulated, status
                from console_agents where id = %s
            ''', (row['resolved_agent_id'],))
        endpoint_url = None
        token = None
        if agent_row and not agent_row['is_simulated'] and agent_row['endpoint_url'] and agent_row['outbound_token_enc']:
            endpoint_url = agent_row['endpoint_url']
            token = security.decrypt(agent_row['outbound_token_enc'])

    agent_data = _fetch_agent_video_quality(endpoint_url, token, str(console_id)) if endpoint_url and token else None
    agent_reachable = agent_data is not None

    route_code = row.get('network_route') or 'lan'
    if agent_reachable and isinstance(agent_data.get('configured'), dict):
        configured = dict(agent_data['configured'])
        console_req = dict(configured.get('console_request') or _PS5_DEFAULT_CONSOLE_REQUEST)
        player_cfg = dict(configured.get('player_webrtc') or {})
    else:
        console_req = (
            dict(_PS5_DEFAULT_CONSOLE_REQUEST)
            if row['platform_code'] == 'PS5' and route_code == 'internet_psn'
            else {
                'resolution': row.get('resolution') or '720p',
                'fps': int(row.get('fps') or 30),
                'quality': None,
                'bitrate_kbps': int(row.get('bitrate_kbps') or 6000),
                'codec': str(row.get('codec') or 'h264').upper(),
            }
        )
        player_cfg = {
            'codec': None,
            'encoder': None,
            'hardware': None,
            'preset': None,
            'prefer_h264': None,
            'passthrough': None,
            'fps_adaptive': None,
            'agent_max_kbps': None,
        }

    player_cfg['panel_max_kbps'] = player_max_kbps
    configured_out = {
        'console_request': console_req,
        'player_webrtc': player_cfg,
        'network_route': route_code,
    }

    effective = agent_data.get('effective') if agent_reachable and isinstance(agent_data.get('effective'), dict) else None
    active_session = bool(agent_reachable and agent_data.get('active_session') is True and effective is not None)
    alerts = build_quality_alerts(active_session=active_session, effective=effective, configured=configured_out)

    return {
        'console_id': str(console_id),
        'platform_code': row['platform_code'],
        'mode': 'effective' if active_session else 'configured',
        'active_session': active_session,
        'active_session_in_panel': active_db is not None,
        'agent_reachable': agent_reachable,
        'network_route': route_code,
        'configured': configured_out,
        'effective': effective,
        'alerts': alerts,
    }
