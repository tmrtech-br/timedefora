"""Card #353: contadores de recriação do encoder, IDRs forçados e endpoint somente-leitura de qualidade."""
from fractions import Fraction
from types import SimpleNamespace

import av
import numpy as np
from aiortc import RTCRtpCodecParameters
from fastapi.testclient import TestClient

from consoleagent.config import AgentConfig
from consoleagent.media_telemetry import ObservedEncoder, VideoTelemetry
from consoleagent.server import configured_ps5_video_quality, create_app
from consoleagent.video_encoder import HardwareH264, encoder_for

CODEC = RTCRtpCodecParameters(
    mimeType='video/H264',
    clockRate=90000,
    parameters={'profile-level-id': '42001f', 'packetization-mode': '1'},
)


def _frame(i: int, width: int = 320, height: int = 180, step: int = 3000):
    arr = np.full((height, width, 3), (i * 17) % 255, dtype=np.uint8)
    frame = av.VideoFrame.from_ndarray(arr, format='rgb24').reformat(format='yuv420p')
    frame.pts, frame.time_base = i * step, Fraction(1, 90000)
    return frame


def test_encoder_counts_recreations_by_reason_and_forced_idrs():
    rate = [30]
    enc = encoder_for(CODEC, 6000, preset='ultrafast', frame_rate_source=lambda: rate[0])
    metrics = VideoTelemetry()
    observed = ObservedEncoder(enc, metrics)

    # Abertura inicial: 0 recriações, 1 IDR forçado
    observed.encode(_frame(0))
    assert enc.encoder_opens == 1
    assert enc.encoder_recreations == 0
    assert enc.forced_idrs == 1

    # Quadro comum sem reset e sem force_keyframe
    observed.encode(_frame(1), force_keyframe=False)
    assert enc.encoder_recreations == 0
    assert enc.forced_idrs == 1

    # IDR forçado por PLI/chamador sem recriar encoder
    observed.encode(_frame(2), force_keyframe=True)
    assert enc.encoder_recreations == 0
    assert enc.forced_idrs == 2

    # Mudança de bitrate >10% -> recria encoder e força IDR
    enc.target_bitrate = 1_500_000
    observed.encode(_frame(3))
    assert enc.encoder_recreations == 1
    assert enc.recreation_reasons == {'bitrate': 1}
    assert enc.forced_idrs == 3

    # Mudança de resolução -> recria encoder e força IDR
    observed.encode(_frame(4, width=640, height=360))
    assert enc.encoder_recreations == 2
    assert enc.recreation_reasons == {'bitrate': 1, 'resolution': 1}
    assert enc.forced_idrs == 4

    # Mudança de framerate -> recria encoder e força IDR
    rate[0] = 60
    observed.encode(_frame(5, width=640, height=360, step=1500))
    assert enc.encoder_recreations == 3
    assert enc.recreation_reasons == {'bitrate': 1, 'resolution': 1, 'framerate': 1}
    assert enc.forced_idrs == 5

    # Snapshot de 10 s: 3 recriações -> 18/min; 5 IDRs -> 30/min
    row = metrics.snapshot(10.0)
    assert row['encoder_recriacoes'] == 3
    assert row['encoder_recriacoes_por_min'] == 18.0
    assert row['encoder_recriacoes_total'] == 3
    assert row['idrs_forcados'] == 5
    assert row['idrs_forcados_por_min'] == 30.0
    assert row['idrs_forcados_total'] == 5
    assert row['encoder_recriacoes_motivos'] == {'bitrate': 1, 'resolution': 1, 'framerate': 1}

    # Próxima janela sem eventos zera contadores da janela e preserva totais
    row2 = metrics.snapshot(10.0)
    assert row2['encoder_recriacoes'] == 0
    assert row2['encoder_recriacoes_por_min'] == 0.0
    assert row2['encoder_recriacoes_total'] == 3
    assert row2['idrs_forcados'] == 0
    assert row2['idrs_forcados_total'] == 5
    assert row2['encoder_recriacoes_motivos'] == {}


def test_hardware_fallback_after_open_counts_hardware_fallback_recreation(monkeypatch):
    enc = HardwareH264(4000, 'ultrafast', 'nvenc')
    calls = {'n': 0}

    def fake_open_hw(self, frame, bitrate):
        calls['n'] += 1
        if calls['n'] == 1:
            return super(HardwareH264, self)._open(frame, bitrate)
        raise av.FFmpegError(1, 'nvenc failed')

    monkeypatch.setattr(HardwareH264, '_open_hardware', fake_open_hw)
    enc.encode(_frame(0))
    assert enc.encoder_opens == 1
    assert enc.encoder_recreations == 0

    # Força reset (mudança de resolução) -> 2ª tentativa de HW falha -> fallback libx264
    enc.encode(_frame(1, width=640, height=360))
    assert enc.hardware is None
    assert enc.encoder_recreations == 1
    assert enc.recreation_reasons == {'hardware_fallback': 1}
    assert enc.forced_idrs >= 2


def test_configured_ps5_video_quality_combinations():
    base = AgentConfig(api_url='http://127.0.0.1:8000', agent_token='a', api_to_agent_token='b')
    default_q = configured_ps5_video_quality(base)
    assert default_q['console_request'] == {
        'resolution': '720p', 'fps': 30, 'quality': 'medium', 'bitrate_kbps': 6000, 'codec': 'H.264',
    }
    assert default_q['player_webrtc']['codec'] == 'VP8'
    assert default_q['player_webrtc']['encoder'] == 'libvpx'

    nvenc_cfg = AgentConfig(
        api_url='http://127.0.0.1:8000', agent_token='a', api_to_agent_token='b',
        ps5_psn_720p_high_enabled=True, ps5_psn_fps60_enabled=True,
        prefer_h264=True, video_h264_hardware='nvenc', video_fps_adaptive_enabled=True,
    )
    nvenc_q = configured_ps5_video_quality(nvenc_cfg)
    assert nvenc_q['console_request'] == {
        'resolution': '720p', 'fps': 60, 'quality': 'high', 'bitrate_kbps': 10000, 'codec': 'H.264',
    }
    assert nvenc_q['player_webrtc']['codec'] == 'H.264'
    assert nvenc_q['player_webrtc']['encoder'] == 'h264_nvenc'
    assert nvenc_q['player_webrtc']['fps_adaptive'] is True

    ps5_1080p_cfg = AgentConfig(
        api_url='http://127.0.0.1:8000', agent_token='a', api_to_agent_token='b',
        ps5_psn_1080p_enabled=True, prefer_h264=True, video_h264_hardware='nvenc',
    )
    q1080 = configured_ps5_video_quality(ps5_1080p_cfg)
    assert q1080['console_request']['resolution'] == '1080p'
    assert q1080['console_request']['bitrate_kbps'] == 15000
    assert q1080['player_webrtc']['encoder'] == 'libx264'


def test_video_quality_endpoint_auth_and_active_vs_idle():
    cfg = AgentConfig(
        api_url='http://127.0.0.1:8000', agent_token='a', api_to_agent_token='secret-token',
        ps5_psn_720p_high_enabled=True, ps5_psn_fps60_enabled=True,
        prefer_h264=True, video_h264_hardware='nvenc',
    )
    app = create_app(cfg)
    client = TestClient(app)

    # Sem credencial -> 401
    assert client.get('/v1/consoles/ps5-1/video-quality').status_code == 401

    headers = {'Authorization': 'Bearer secret-token'}
    res_idle = client.get('/v1/consoles/ps5-1/video-quality', headers=headers)
    assert res_idle.status_code == 200
    body_idle = res_idle.json()
    assert body_idle['ok'] is True
    assert body_idle['active_session'] is False
    assert body_idle['effective'] is None
    assert body_idle['configured']['console_request']['bitrate_kbps'] == 10000
    assert body_idle['configured']['player_webrtc']['encoder'] == 'h264_nvenc'
    # Não cria runtime ao consultar
    assert 'ps5-1' not in app.state.runtimes

    # Simula sessão ativa no WebRtcHub
    metrics = VideoTelemetry()
    metrics.codec = 'video/H264'
    metrics.profile_level = '42001f'
    metrics.encoder = 'h264_nvenc'
    metrics.size = [1280, 720]
    metrics.target = 4_000_000
    metrics.last_report = {
        'codec': 'video/H264',
        'perfil_nivel': '42001f',
        'encoder': 'h264_nvenc',
        'resolucao': [1280, 720],
        'fps_recebido': 59.8,
        'fps_enviado': 30.0,
        'bitrate_alvo_bps': 4_000_000,
        'bitrate_efetivo_bps': 3_820_000,
        'rota_ice': 'direto',
        'encoder_recriacoes_por_min': 6.0,
        'idrs_forcados': 1,
    }
    metrics.last_report_at = 1765800000.0
    app.state.webrtc.peers['ps5-1'] = {
        'session_id': 'sess-1',
        'metrics': metrics,
        'video': SimpleNamespace(fps=lambda: 30.0),
        'device_family': 'desktop',
        'ice_route': lambda: 'direto',
    }

    res_live = client.get('/v1/consoles/ps5-1/video-quality', headers=headers)
    assert res_live.status_code == 200
    body_live = res_live.json()
    assert body_live['active_session'] is True
    eff = body_live['effective']
    assert eff['codec'] == 'video/H264'
    assert eff['profile_level'] == '42001f'
    assert eff['encoder'] == 'h264_nvenc'
    assert eff['bitrate_effective_kbps'] == 3820
    assert eff['route_ice'] == 'direto'
    assert eff['encoder_recreations_per_min'] == 6.0
    assert eff['forced_idrs'] == 1
