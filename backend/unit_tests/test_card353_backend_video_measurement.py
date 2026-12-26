"""Card #353: testes unitários para video_diag_store, schema de telemetria e video_quality."""
from contextlib import contextmanager
import uuid

import pytest
from pydantic import ValidationError

from app.routers.play import VideoDiagIn, _device_family_from_ua
from app.services import video_diag_store, video_quality


def test_video_diag_store_pc_vs_mobile_same_session_comparison():
    video_diag_store.clear()
    sid = str(uuid.uuid4())

    # 2 amostras no PC (upscale 1.5x, bitrate oscilando)
    video_diag_store.record_sample(
        sid,
        device_family='desktop',
        browser_family='Chrome',
        os_family='Windows',
        metrics={
            'frame_width': 1280, 'frame_height': 720,
            'display_width': 1920, 'display_height': 1080, 'device_pixel_ratio': 1.0,
            'physical_display_width': 1920, 'physical_display_height': 1080, 'scale_factor': 1.5,
            'frames_per_second': 30.0, 'bitrate_kbps': 3800, 'qp_avg': 34.0,
            'qp_sum': 10200, 'frames_decoded': 300, 'frames_received': 302, 'frames_dropped': 2,
            'key_frames_decoded': 5, 'pli_count': 1, 'nack_count': 4, 'fir_count': 0,
            'packets_lost': 0, 'freeze_count': 0, 'total_freezes_duration': 0.0,
            'jitter_ms': 12.0, 'jitter_buffer_ms': 18.0, 'jitter_buffer_delay': 5.4, 'decode_ms': 4.2,
            'codec': 'video/H264', 'profile_level_id': '42001f',
            'decoder_implementation': 'D3D11VideoDecoder', 'power_efficient_decoder': True,
        },
    )
    video_diag_store.record_sample(
        sid,
        device_family='desktop',
        browser_family='Chrome',
        os_family='Windows',
        metrics={
            'frame_width': 1280, 'frame_height': 720,
            'display_width': 1920, 'display_height': 1080, 'device_pixel_ratio': 1.0,
            'physical_display_width': 1920, 'physical_display_height': 1080, 'scale_factor': 1.5,
            'frames_per_second': 30.0, 'bitrate_kbps': 2200, 'qp_avg': 41.0,
            'qp_sum': 22500, 'frames_decoded': 600, 'frames_received': 604, 'frames_dropped': 3,
            'key_frames_decoded': 9, 'pli_count': 2, 'nack_count': 8, 'fir_count': 0,
            'packets_lost': 0, 'freeze_count': 1, 'total_freezes_duration': 0.3,
            'jitter_ms': 14.0, 'jitter_buffer_ms': 20.0, 'jitter_buffer_delay': 12.0, 'decode_ms': 4.8,
            'codec': 'video/H264', 'profile_level_id': '42001f',
            'decoder_implementation': 'D3D11VideoDecoder', 'power_efficient_decoder': True,
        },
    )

    # 1 amostra no celular na mesma sessão (fator de escala 0.7x)
    video_diag_store.record_sample(
        sid,
        device_family='ios',
        browser_family='Safari',
        os_family='iOS',
        metrics={
            'frame_width': 1280, 'frame_height': 720,
            'display_width': 448, 'display_height': 252, 'device_pixel_ratio': 2.0,
            'physical_display_width': 896, 'physical_display_height': 504, 'scale_factor': 0.7,
            'frames_per_second': 30.0, 'bitrate_kbps': 3900, 'qp_avg': 31.0,
            'qp_sum': 9300, 'frames_decoded': 300, 'frames_received': 300, 'frames_dropped': 0,
            'key_frames_decoded': 3, 'pli_count': 0, 'nack_count': 1, 'fir_count': 0,
            'packets_lost': 0, 'freeze_count': 0, 'total_freezes_duration': 0.0,
            'jitter_ms': 25.0, 'jitter_buffer_ms': 32.0, 'jitter_buffer_delay': 9.6, 'decode_ms': 3.1,
            'codec': 'video/H264', 'profile_level_id': '42001f',
            'decoder_implementation': 'VideoToolbox', 'power_efficient_decoder': True,
        },
    )

    rep = video_diag_store.session_report(sid)
    assert rep['total_samples'] == 3
    assert rep['pc']['samples'] == 2
    assert rep['celular']['samples'] == 1
    assert rep['pc']['qp_cumulative_avg'] == 37.5
    assert rep['celular']['qp_cumulative_avg'] == 31.0
    assert rep['pc']['decoders'] == ['D3D11VideoDecoder']
    assert rep['celular']['decoders'] == ['VideoToolbox']
    assert rep['comparison']['scale_factor'] == {
        'pc_p50': 1.5, 'celular_p50': 0.7, 'diff_pc_minus_celular': 0.8,
    }
    assert rep['comparison']['bitrate_kbps']['celular_p50'] == 3900.0
    assert rep['pc']['counters_max']['key_frames_decoded'] == 9
    assert rep['pc']['counters_max']['pli_count'] == 2
    assert rep['pc']['counters_max']['nack_count'] == 8


def test_video_diag_schema_rejects_pii_and_extra_fields():
    # Aceita payload limpo
    valid = VideoDiagIn(
        browser_family='Chrome',
        os_family='Windows',
        metrics={
            'frame_width': 1280, 'frame_height': 720, 'scale_factor': 1.5,
            'codec': 'video/H264', 'profile_level_id': '42001F',
            'decoder_implementation': 'FFmpeg', 'power_efficient_decoder': False,
        },
    )
    assert valid.metrics.profile_level_id == '42001f'

    # Rejeita campos extras / PII
    with pytest.raises(ValidationError):
        VideoDiagIn(browser_family='Chrome', os_family='Windows', metrics={'email': 'x@y.com'})
    with pytest.raises(ValidationError):
        VideoDiagIn(browser_family='Chrome', os_family='Windows', ip='1.2.3.4', metrics={})
    with pytest.raises(ValidationError):
        VideoDiagIn(browser_family='Chrome', os_family='Windows', metrics={'ssrc': 12345})

    assert _device_family_from_ua('Mozilla/5.0 (iPhone; CPU iPhone OS 18_0)') == 'ios'
    assert _device_family_from_ua('Mozilla/5.0 (Linux; Android 15)') == 'android'
    assert _device_family_from_ua('Mozilla/5.0 (Windows NT 10.0; Win64; x64)') == 'desktop'
    assert _device_family_from_ua('') is None


def test_build_quality_alerts_nvenc_and_vp8_rules():
    # Sessão ativa NVENC + H.264 -> sem alertas
    assert video_quality.build_quality_alerts(
        active_session=True,
        effective={'codec': 'video/H264', 'encoder': 'h264_nvenc'},
        configured=None,
    ) == []

    # Sessão ativa passthrough + H.264 -> sem alertas
    assert video_quality.build_quality_alerts(
        active_session=True,
        effective={'codec': 'video/H264', 'encoder': 'passthrough'},
        configured=None,
    ) == []

    # Sessão ativa libx264 -> alerta encoder != nvenc
    alerts_sw = video_quality.build_quality_alerts(
        active_session=True,
        effective={'codec': 'video/H264', 'encoder': 'libx264'},
        configured=None,
    )
    assert [a['code'] for a in alerts_sw] == ['encoder_not_nvenc']

    # Sessão ativa VP8 + libvpx -> ambos alertas
    alerts_vp8 = video_quality.build_quality_alerts(
        active_session=True,
        effective={'codec': 'video/VP8', 'encoder': 'libvpx'},
        configured=None,
    )
    assert {a['code'] for a in alerts_vp8} == {'codec_vp8', 'encoder_not_nvenc'}

    # Sem sessão ativa, configurado VP8/libvpx -> alertas de configuração
    alerts_cfg = video_quality.build_quality_alerts(
        active_session=False,
        effective=None,
        configured={'player_webrtc': {'codec': 'VP8', 'encoder': 'libvpx', 'hardware': None}},
    )
    assert {a['code'] for a in alerts_cfg} == {'codec_vp8_configured', 'encoder_not_nvenc_configured'}

    # Sem sessão ativa, configurado H.264/NVENC -> sem alertas
    assert video_quality.build_quality_alerts(
        active_session=False,
        effective=None,
        configured={'player_webrtc': {'codec': 'H.264', 'encoder': 'h264_nvenc', 'hardware': 'nvenc'}},
    ) == []


def test_get_console_video_quality_graceful_fallback_when_agent_offline(monkeypatch):
    cid = str(uuid.uuid4())
    aid = str(uuid.uuid4())

    @contextmanager
    def fake_tx():
        yield object()

    rows = iter([
        {
            'id': cid, 'owner_user_id': None, 'platform_code': 'PS5',
            'method': 'remote_play_native', 'network_route': 'internet_psn',
            'resolution': '720p', 'fps': 30, 'codec': 'h264', 'bitrate_kbps': 6000,
            'resolved_agent_id': aid,
        },
        None,  # active_db
        {
            'id': aid, 'endpoint_url': 'https://agent.example', 'outbound_token_enc': 'enc',
            'is_simulated': False, 'status': 'online',
        },
    ])
    monkeypatch.setattr(video_quality, 'tx', fake_tx)
    monkeypatch.setattr(video_quality, 'one', lambda conn, sql, params=None: next(rows))
    monkeypatch.setattr(video_quality, 'get_settings', lambda conn: {'player_video_max_kbps': 4000})
    monkeypatch.setattr(video_quality.security, 'decrypt', lambda val: 'plain-token')
    monkeypatch.setattr(video_quality, '_fetch_agent_video_quality', lambda url, tok, c: None)

    out = video_quality.get_console_video_quality(cid)
    assert out['mode'] == 'configured'
    assert out['active_session'] is False
    assert out['agent_reachable'] is False
    assert out['configured']['player_webrtc']['panel_max_kbps'] == 4000
    assert out['configured']['console_request']['resolution'] == '720p'


def test_tablet_android_desktop_hint_is_consistent_and_not_authoritative(monkeypatch):
    from app.routers import play
    linux = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130 Safari/537.36'
    assert play._device_family_from_ua(linux, '"Android"') == 'android'
    assert play._device_family_from_ua(linux, '') == 'desktop'
    assert play._device_family_from_ua('Mozilla/5.0 (Windows NT 10.0)', '"Android"') == 'desktop'
    assert play._device_family_from_ua('Mozilla/5.0 (iPad; CPU OS 18)', '"Android"') == 'ios'
    assert play._device_family_from_ua(linux, '"Android", "Windows"') == 'desktop'
    captured = {}
    monkeypatch.setattr(play.sessions, 'webrtc_offer', lambda sid, token, offer: captured.update(offer) or {})
    play.session_webrtc(uuid.uuid4(), play.WebRtcOfferIn(offer={'device_family': 'desktop'}),
                        'token', linux, '"Android"')
    assert captured['device_family'] == 'android'


def test_webrtc_tablet_hint_only_changes_video_family(monkeypatch):
    from app.routers import play
    seen = []
    monkeypatch.setattr(play.sessions, 'webrtc_offer', lambda sid, token, offer: seen.append((token, offer)) or {})
    linux = 'Mozilla/5.0 (X11; Linux x86_64) Chrome/130'
    play.session_webrtc(uuid.uuid4(), play.WebRtcOfferIn(offer={'type': 'offer', 'sdp': 'x', 'video_android_tablet': True}),
                        'control-token', linux, '"Linux"')
    assert seen[-1][0] == 'control-token' and seen[-1][1]['device_family'] == 'android'
    assert 'video_android_tablet' not in seen[-1][1]
    play.session_webrtc(uuid.uuid4(), play.WebRtcOfferIn(offer={'video_android_tablet': True}),
                        'control-token', 'Mozilla/5.0 (Windows NT 10.0)', '"Windows"')
    assert seen[-1][1]['device_family'] == 'desktop'
    play.session_webrtc(uuid.uuid4(), play.WebRtcOfferIn(offer={'video_android_tablet': 'true'}),
                        'control-token', linux, '"Linux"')
    assert seen[-1][1]['device_family'] == 'desktop'
