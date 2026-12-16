"""#364: SDP sintético, RTCP real e relógio controlado; sem console ou rede."""
import asyncio
import copy
from fractions import Fraction
from types import SimpleNamespace as NS

import av
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection, RTCRtpSender, rtp
from aiortc.sdp import SessionDescription

from consoleagent import video_encoder as ve
from consoleagent.video_quality import DirectFloor, QualityExperiment, attach_direct_floor
from test_h264_main import main_codec, no_network
from test_ps5_backend_association import http_agent, CID


@pytest.mark.parametrize('family,profiles,experimental', [
    ('ios', ('640c1f', '42e01f'), False),
    ('android', ('42e01f', '42001f'), False),
    ('desktop', ('4d4028', '42e01f'), True),
    ('android', ('4d001f', '42e01f'), True),
    ('ios', ('4d801f', '42e01f'), False),  # constrained baseline, não Main
])
@pytest.mark.parametrize('mode', ['encode', 'passthrough'])
def test_offer_falls_back_per_connection(monkeypatch, caplog, family, profiles, experimental, mode):
    from consoleagent.webrtc import WebRtcHub
    from consoleagent import perf_diagnostics
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: None)
    before = copy.deepcopy(RTCRtpSender.getCapabilities('video'))
    q = QualityExperiment(enabled=True, mode=mode, fast_start=True, source_resolution='1080p')
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = WebRtcHub(audio=False, prefer_h264=True)
        frame = av.VideoFrame(1920, 1080, 'yuv420p')
        link = NS(running=True, video_fps=30, video_max_width=1920,
                  video_frame=lambda: frame, video_quality_experiment=q)
        link.encoded_video_track = lambda fallback: EncodedH264Buffer().make_track(lambda: None, fallback)
        try:
            peer.addTransceiver('video', direction='recvonly')
            offer = SessionDescription.parse((await peer.createOffer()).sdp)
            codecs = [main_codec(p, asymmetry='1') for p in profiles]
            for i, codec in enumerate(codecs):
                codec.payloadType = 110 + i
            offer.media[0].rtp.codecs = codecs
            offer.media[0].fmt = [c.payloadType for c in codecs]
            with caplog.at_level('INFO'):
                answer, _ = await hub.answer('offline', 'offline', dict(type='offer', sdp=str(offer),
                    device_family=family, max_kbps=6000, user_agent='secret-user-agent'), link)
            entry = hub.peers['offline']
            track = entry['video']
            codec = SessionDescription.parse(answer['sdp']).media[0].rtp.codecs[0]
            sender = next(t.sender for t in entry['pc'].getTransceivers() if t.kind == 'video')
            if not experimental:
                assert codec.parameters['profile-level-id'].endswith('1f')
                assert (await track.recv()).width == 1280
                await sender._next_encoded_frame(codec, track)
                encoder = sender._RTCRtpSender__encoder.encoder
                assert not isinstance(encoder, ve.QualityNVENC)
                assert encoder.max_bitrate == 6_000_000
                assert 'quality_experiment_fallback' in caplog.text
                assert 'secret-user-agent' not in caplog.text
            else:
                assert codec.parameters['profile-level-id'].endswith('28')
            assert link.video_quality_experiment is q
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline', ()):
                await entry['closing_task']
            await peer.close()
    asyncio.run(run())
    assert before == RTCRtpSender.getCapabilities('video')


def test_clean_rr_and_pli_do_not_oscillate_six_mbps(monkeypatch):
    clock = [100.]
    floor = DirectFloor(6_000_000, lambda: clock[0], fast=True)
    async def noop(packet):
        pass
    sender = NS(_ssrc=42, _handle_rtcp_packet=noop)
    attach_direct_floor(sender, floor)
    monkeypatch.setattr(ve.time, 'monotonic', lambda: clock[0])
    keys = []
    monkeypatch.setattr(ve.PresetH264, '_encode_frame', lambda self, frame, key: iter(keys.append(key) or []))
    encoder = ve.QualityNVENC(6000, QualityExperiment(enabled=True, fast_start=True), main_codec(),
                             floor_source=lambda: floor.value('direto', .003))
    encoder.codec = NS(width=1920, height=1080, framerate=Fraction(30), bit_rate=6_000_000)
    async def run():
        for i in range(60):
            clock[0] += 1
            report = rtp.RtcpReceiverInfo(ssrc=42, fraction_lost=0, packets_lost=0,
                highest_sequence=i, jitter=0, lsr=0, dlsr=0)
            await sender._handle_rtcp_packet(rtp.RtcpRrPacket(ssrc=7, reports=[report]))
            if i % 7 == 0:
                await sender._handle_rtcp_packet(rtp.RtcpPsfbPacket(fmt=rtp.RTCP_PSFB_PLI, ssrc=7, media_ssrc=42))
            encoder.target_bitrate = (2_500_000, 3_203_680, 5_600_000)[i % 3]
            list(encoder._encode_frame(NS(width=1920), False))
            assert encoder.target_bitrate == 6_000_000
    asyncio.run(run())
    assert encoder.codec.bit_rate == 6_000_000 and encoder.rate_reconfigurations == 0
    assert not any(keys)


@pytest.mark.parametrize('damage', ['loss', 'rtt'])
def test_fast_rate_requires_five_seconds_of_continuous_down_target(monkeypatch, damage):
    clock = [100.]
    monkeypatch.setattr(ve.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(ve.PresetH264, '_encode_frame', lambda *a: iter([]))
    floor = DirectFloor(6_000_000, lambda: clock[0], fast=True)
    floor.report(0)
    rtt = [.003]
    assert floor.value('direto', rtt[0]) == 6_000_000
    encoder = ve.QualityNVENC(6000, QualityExperiment(enabled=True, fast_start=True), main_codec(),
                             floor_source=lambda: floor.value('direto', rtt[0]))
    encoder.codec = NS(width=1920, height=1080, framerate=Fraction(30), bit_rate=6_000_000)
    encoder._rate_changed_at = 0
    if damage == 'loss':
        floor.report(12)
    else:
        rtt[0] = .016  # RTT ainda <20ms, mas +13ms sobre o mínimo
    encoder.target_bitrate = 2_000_000  # mesmo uma queda >50% não contorna a histerese
    for delta in (0, 1, 4.99):
        clock[0] = 100 + delta
        list(encoder._encode_frame(NS(width=1920), False))
        assert encoder.codec.bit_rate == 6_000_000
    clock[0] = 105
    list(encoder._encode_frame(NS(width=1920), False))
    assert encoder.codec.bit_rate == 2_000_000 and encoder.rate_reconfigurations == 1


def test_down_window_is_cancelled_when_healthy_ceiling_returns(monkeypatch):
    clock = [100.]
    floor_value = [0]
    monkeypatch.setattr(ve.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(ve.PresetH264, '_encode_frame', lambda *a: iter([]))
    encoder = ve.QualityNVENC(6000, QualityExperiment(enabled=True, fast_start=True), main_codec(),
                             floor_source=lambda: floor_value[0])
    encoder.codec = NS(width=1920, height=1080, framerate=Fraction(30), bit_rate=6_000_000)
    encoder.target_bitrate = 3_000_000
    for offset, floor in ((0, 0), (4, 6_000_000), (5, 0), (9, 0)):
        clock[0], floor_value[0] = 100 + offset, floor
        list(encoder._encode_frame(NS(width=1920), False))
        assert encoder.codec.bit_rate == 6_000_000
    clock[0] = 110
    list(encoder._encode_frame(NS(width=1920), False))
    assert encoder.codec.bit_rate == 3_000_000


def test_state_interval_is_idle_keepalive_and_changes_send_immediately(monkeypatch):
    from pyremoteplay.controller import Controller
    clock = [100.]
    monkeypatch.setattr('pyremoteplay.controller.time', NS(monotonic=lambda: clock[0]))
    writes = []
    pad = Controller(NS(is_ready=True, is_stopped=False,
                        stream=NS(send_feedback=lambda *a, **kw: writes.append(kw['state']))))
    pad.stick('right', point=(.5, 0))
    pad.update_sticks()
    for offset in (.01, .02, .03):
        clock[0] = 100 + offset
        pad.update_sticks()
    assert len(writes) == 1  # estado idêntico não é reenviado a cada heartbeat do browser
    clock[0] = 100.218
    pad.update_sticks()
    assert len(writes) == 2  # keepalive ~200ms, sem fila
    for value in (.7, -.7, .3, 0):
        pad.stick('right', point=(value, 0))
    clock[0] += .001
    pad.update_sticks()
    assert len(writes) == 3 and writes[-1].right.x == 0  # só estado mais novo, sem replay


def test_unavailable_exception_is_logged_at_http_boundary(http_agent, monkeypatch, caplog):
    from consoleagent.webrtc import WebRtcUnavailable
    client, app, guard, payload, config, link = http_agent
    headers = {'Authorization': 'Bearer synthetic'}
    def call(action, **extra):
        return client.post(f'/v1/consoles/{CID}/{action}', json=payload | extra, headers=headers)
    call('stream/status')
    link._on = True
    assert call('stream/start', session_id='s').json()['ok']
    async def unavailable(*args, **kwargs):
        raise WebRtcUnavailable('Negociacao H.264 PS5 indisponivel nesta versao.')
    monkeypatch.setattr(app.state.webrtc, 'answer', unavailable)
    with caplog.at_level('WARNING'):
        result = call('stream/webrtc', session_id='s', offer={'type': 'offer', 'sdp': 'synthetic'})
    assert result.json()['ok'] is False
    assert 'Negociacao H.264 PS5 indisponivel nesta versao.' in caplog.text
