"""#363 fase 2: teto efetivo painel x experimento, partida no teto e FPS estavel (tudo opt-in)."""
import asyncio
from fractions import Fraction
from types import SimpleNamespace as NS

import av
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection
from aiortc.sdp import SessionDescription

from consoleagent import video_encoder as ve
from consoleagent.fps_adapter import FpsController
from consoleagent.video_quality import DirectFloor, QualityExperiment
from test_h264_main import main_codec


def test_phase2_flags_default_off_and_validated():
    q = QualityExperiment.from_local({'enabled': True})
    assert q.fast_start is False and q.stable_fps is False
    q = QualityExperiment.from_local({'enabled': True, 'fast_start': True, 'stable_fps': True})
    assert q.fast_start and q.stable_fps
    for key in ('fast_start', 'stable_fps'):
        with pytest.raises(ValueError):
            QualityExperiment.from_local({'enabled': True, key: 1})


def _floor(clock, **kw):
    return DirectFloor(8_000_000, lambda: clock[0], **kw)


def test_fast_floor_starts_at_ceiling_without_rr_then_requires_evidence():
    clock = [100.]
    f = _floor(clock, fast=True)
    assert f.value('direto', None) == 8_000_000      # largura: sem RR/RTT ainda
    assert f.value('direto', -0.004) == 8_000_000    # primeira amostra de RTT invalida
    assert f.value('relay', .003) == 0 and f.value(None, .003) == 0
    clock[0] += 11                                   # fim da graca, sem evidencia
    assert f.value('direto', .003) == 0
    f.report(0)
    assert f.value('direto', .003) == 8_000_000
    assert f.value('direto', .050) == 0 and f.value('direto', None) == 0
    clock[0] += 4                                    # RR velho
    assert f.value('direto', .003) == 0


def test_fast_floor_hysteresis_after_damage():
    clock = [100.]
    f = _floor(clock, fast=True)
    f.report(0)
    assert f.value('direto', .003)
    f.report(12)                                     # perda: derruba o piso
    assert f.value('direto', .003) == 0
    clock[0] += 5
    f.report(0)
    assert f.value('direto', .003) == 0              # ainda dentro da janela de recuperacao
    clock[0] += 4
    f.report(0)
    assert f.value('direto', .003) == 8_000_000
    f.damage()                                       # NACK/PLI
    clock[0] += 7
    f.report(0)
    assert f.value('direto', .003) == 0
    clock[0] += 2
    f.report(0)
    assert f.value('direto', .003) == 8_000_000


def test_legacy_floor_unchanged_when_not_fast():
    clock = [10.]
    f = DirectFloor(4_000_000, lambda: clock[0])
    assert f.value('direto', None) == 0 and f.value('direto', .003) == 0   # sem RR nada
    f.report(0)
    assert f.value('direto', .003) == 4_000_000
    f.report(8)                                      # perda nao-zero nao derruba fora do modo fast...
    assert f.value('direto', .003) == 0              # ...mas loss != 0 ja zera (comportamento da fase 1)
    f.report(0)
    assert f.value('direto', .003) == 4_000_000


def test_rate_does_not_churn_on_remb_dip_when_floor_at_ceiling(monkeypatch):
    now = [100.]
    monkeypatch.setattr(ve.time, 'monotonic', lambda: now[0])
    healthy = [True]
    q = QualityExperiment(enabled=True, max_kbps=10000)
    e = ve.QualityNVENC(8000, q, main_codec(), floor_source=lambda: 8_000_000 if healthy[0] else 0)
    e.codec = NS(width=1920, height=1080, framerate=Fraction(30), bit_rate=8_000_000)
    e._rate_changed_at = 0.
    monkeypatch.setattr(ve.PresetH264, '_encode_frame', lambda *a: iter([]))
    for remb in (11_000_000, 4_500_000, 5_000_000, 12_000_000):   # ciclo de sonda do Chrome
        now[0] += 15
        e.target_bitrate = remb
        list(e._encode_frame(NS(width=1920), False))
    assert e.codec.bit_rate == 8_000_000 and e.rate_reconfigurations == 0
    healthy[0] = False                                # evidencia some: REMB volta a mandar
    e.target_bitrate = 3_000_000
    list(e._encode_frame(NS(width=1920), False))
    assert e.codec.bit_rate == 3_000_000


def test_fps_dip_suppressed_only_on_healthy_direct_route():
    clock = [0.]
    healthy = [True]
    c = FpsController(lambda: clock[0], suppress_down=lambda: healthy[0], down_bps=3_500_000, down_seconds=8.0)
    c.fps = 60
    for _ in range(20):
        clock[0] += 1
        assert c.on_remb(1_400_000) is None
    assert c.fps == 60
    healthy[0] = False
    clock[0] += 1
    c.on_remb(1_400_000)
    clock[0] += 9
    assert c.on_remb(1_400_000) == 30
    legacy = FpsController(lambda: clock[0])
    legacy.fps = 60
    legacy.on_remb(1_000_000)
    clock[0] += 3
    assert legacy.on_remb(1_000_000) == 30           # padrao inalterado
    broken = FpsController(lambda: clock[0], suppress_down=lambda: 1 / 0)
    broken.fps = 60
    broken.on_remb(1_000_000)
    clock[0] += 3
    assert broken.on_remb(1_000_000) == 30           # heuristica quebrada nunca bloqueia a queda


def _hub_encoder(monkeypatch, *, agent_kbps, panel_kbps, experiment, route=None):
    from consoleagent.webrtc import WebRtcHub
    from consoleagent import perf_diagnostics, media_telemetry
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: None)
    monkeypatch.setattr(ve.QualityNVENC, '_encode_frame', lambda *a: iter([b'\x65\x88']))
    if route:
        monkeypatch.setattr(media_telemetry, 'ice_route', lambda transport: route)
    out = {}
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = WebRtcHub(audio=False, max_kbps=agent_kbps)
        frame = av.VideoFrame(1920, 1080, 'yuv420p')
        link = NS(running=True, video_fps=30, video_max_width=1920, video_frame=lambda: frame,
                  video_quality_experiment=experiment)
        link.encoded_video_track = lambda fallback: EncodedH264Buffer().make_track(lambda: None, fallback)
        try:
            peer.addTransceiver('video', direction='recvonly')
            offer = SessionDescription.parse((await peer.createOffer()).sdp)
            offer.media[0].rtp.codecs = [main_codec()]
            offer.media[0].fmt = [110]
            payload = dict(type='offer', sdp=str(offer))
            if panel_kbps is not None:
                payload['max_kbps'] = panel_kbps
            await hub.answer('offline', 'offline', payload, link)
            entry = hub.peers['offline']
            track = entry['video']
            await track.recv()
            sender = next(t.sender for t in entry['pc'].getTransceivers() if t.kind == 'video')
            await sender._next_encoded_frame(main_codec(), track)
            out['encoder'] = sender._RTCRtpSender__encoder.encoder
            out['sender'] = sender
            out['floor'] = out['encoder'].floor_source() if out['encoder'].floor_source else None
        finally:
            await hub.close('offline')
            for item in hub._closing.get('offline', ()):
                await item['closing_task']
            await peer.close()
    asyncio.run(run())
    return out


@pytest.mark.parametrize('agent_kbps,panel,exp_max,expected', [
    (6000, 8000, 8000, 8_000_000),      # video_max_kbps do agente (6000) nao prende o experimento
    (6000, 10000, 12000, 10_000_000),   # painel menor que o experimento vence
    (4000, 20000, 9000, 9_000_000),     # experimento menor que o painel vence
    (6000, None, 8000, 8_000_000),      # sem teto do painel: so o experimento
])
def test_effective_ceiling_is_min_panel_experiment_not_agent(monkeypatch, agent_kbps, panel, exp_max, expected):
    q = QualityExperiment(enabled=True, source_resolution='1080p', max_kbps=exp_max)
    out = _hub_encoder(monkeypatch, agent_kbps=agent_kbps, panel_kbps=panel, experiment=q)
    assert out['encoder'].max_bitrate == expected
    assert out['encoder'].session_ceiling == expected


def test_hub_fast_start_floor_is_effective_ceiling_only_on_direct_route(monkeypatch):
    q = QualityExperiment(enabled=True, source_resolution='1080p', fast_start=True)
    out = _hub_encoder(monkeypatch, agent_kbps=6000, panel_kbps=8000, experiment=q, route='direto')
    assert out['floor'] == 8_000_000                  # grace: sem RR/RTT ainda
    off = _hub_encoder(monkeypatch, agent_kbps=6000, panel_kbps=8000,
                       experiment=QualityExperiment(enabled=True, source_resolution='1080p'), route='direto')
    assert off['floor'] == 0                          # flag desligada: piso legado exige RR
    relay = _hub_encoder(monkeypatch, agent_kbps=6000, panel_kbps=8000, experiment=q, route='relay')
    assert relay['floor'] == 0
