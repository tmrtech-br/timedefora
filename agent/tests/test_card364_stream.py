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
    ('ios', ('42e01f',), False),  # oferta apenas packetization-mode 0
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
    flags = []
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: flags.append(kw['flags']))
    before = copy.deepcopy(RTCRtpSender.getCapabilities('video'))
    q = QualityExperiment(enabled=True, mode=mode, fast_start=True, source_resolution='1080p')
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = WebRtcHub(audio=False, prefer_h264=True, performance_diagnostics_enabled=True)
        frame = av.VideoFrame(1920, 1080, 'yuv420p')
        link = NS(running=True, video_fps=30, video_max_width=1920,
                  video_frame=lambda: frame, video_quality_experiment=q)
        link.encoded_video_track = lambda fallback: EncodedH264Buffer().make_track(lambda: None, fallback)
        try:
            peer.addTransceiver('video', direction='recvonly')
            offer = SessionDescription.parse((await peer.createOffer()).sdp)
            packet_mode = '0' if profiles == ('42e01f',) else '1'
            codecs = [main_codec(p, mode=packet_mode, asymmetry='1') for p in profiles]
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
            assert len(entry['pc'].getTransceivers()) == 1
            assert len(SessionDescription.parse(answer['sdp']).media) == 1
            assert sender.track is track
            if not experimental:
                assert flags and not flags[-1]['hardware_nvenc']
                assert not flags[-1]['passthrough']
                assert 'quality_host_task' not in entry
                assert codec.parameters['profile-level-id'].endswith('1f')
                assert (await track.recv()).width == 1280
                encoded_frame = await sender._next_encoded_frame(codec, track)
                if packet_mode == '0':
                    assert codec.parameters['packetization-mode'] == '0'
                    assert all(1 <= (payload[0] & 31) <= 23 for payload in encoded_frame.payloads)
                    decoder = av.CodecContext.create('h264', 'r')
                    frames = decoder.decode(av.Packet(b''.join(b'\x00\x00\x01' + p for p in encoded_frame.payloads)))
                    assert frames and frames[0].width == 1280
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
def test_fast_rate_reacts_to_congestion_within_two_seconds(monkeypatch, damage):
    clock = [100.]
    monkeypatch.setattr(ve.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(ve.PresetH264, '_encode_frame', lambda *a: iter([]))
    floor = DirectFloor(6_000_000, lambda: clock[0], fast=True)
    floor.report(0)
    rtt = [.003]
    assert floor.value('direto', rtt[0]) == 6_000_000
    encoder = ve.QualityNVENC(6000, QualityExperiment(enabled=True, fast_start=True), main_codec(),
                             floor_source=lambda: floor.value('direto', rtt[0]),
                             congestion_source=floor.congested)
    encoder.codec = NS(width=1920, height=1080, framerate=Fraction(30), bit_rate=6_000_000)
    encoder._rate_changed_at = 0
    if damage == 'loss':
        floor.report(12)
    else:
        rtt[0] = .016  # RTT ainda <20ms, mas +13ms sobre o mínimo
    encoder.target_bitrate = 2_000_000
    for delta in (0, .99):
        clock[0] = 100 + delta
        list(encoder._encode_frame(NS(width=1920), False))
        assert encoder.codec.bit_rate == 6_000_000
    clock[0] = 101
    list(encoder._encode_frame(NS(width=1920), False))
    assert encoder.codec.bit_rate == 2_000_000 and encoder.rate_reconfigurations == 1
    # Recuperação em degraus, mesmo quando o piso volta ao teto.
    rtt[0] = .003
    clock[0] = 110
    floor.report(0)
    encoder.target_bitrate = 6_000_000
    list(encoder._encode_frame(NS(width=1920), False))
    assert encoder.codec.bit_rate == 2_000_000
    clock[0] = 111
    list(encoder._encode_frame(NS(width=1920), False))
    assert encoder.codec.bit_rate == 2_500_000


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


@pytest.mark.parametrize('cause', ['qualidade_nao_suportada', 'negociacao_indisponivel',
                                 'oferta_video_invalida',
                                 'oferta_codec_incompativel'])
def test_other_negotiation_errors_do_not_fall_back(monkeypatch, caplog, cause):
    from consoleagent.webrtc import WebRtcHub, WebRtcUnavailable
    from consoleagent import h264_negotiation, perf_diagnostics
    monkeypatch.setattr(h264_negotiation, 'enable_quality_for_connection', lambda *a, **kw: cause)
    started = []
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: started.append(kw))
    async def run():
        hub = WebRtcHub(audio=False)
        link = NS(video_quality_experiment=QualityExperiment(enabled=True))
        try:
            with pytest.raises(WebRtcUnavailable, match=cause), caplog.at_level('WARNING'):
                await hub.answer('offline', 'offline', {'sdp': 'synthetic'}, link)
            assert cause in caplog.text and 'quality_experiment_fallback' not in caplog.text
            assert not started
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline', ()):
                await entry['closing_task']
    asyncio.run(run())


def test_hub_rejects_1080p60_without_starting_diagnostics(monkeypatch, caplog):
    from pathlib import Path
    from consoleagent.webrtc import WebRtcHub, WebRtcUnavailable
    from consoleagent import perf_diagnostics
    started = []
    monkeypatch.setattr(perf_diagnostics, 'start_performance', lambda *a, **kw: started.append(kw))
    sdp = (Path(__file__).parent / 'fixtures/chrome_desktop_representative.sdp').read_text()
    async def run():
        hub = WebRtcHub(audio=False)
        link = NS(video_max_width=1920, video_fps=60,
                  video_quality_experiment=QualityExperiment(enabled=True))
        try:
            with pytest.raises(WebRtcUnavailable, match='qualidade_nao_suportada'), caplog.at_level('WARNING'):
                await hub.answer('offline', 'offline', {'type': 'offer', 'sdp': sdp}, link)
            assert 'fps=60' in caplog.text and 'quality_experiment_fallback' not in caplog.text
            assert not started
        finally:
            await hub.close('offline')
            for entry in hub._closing.get('offline', ()):
                await entry['closing_task']
    asyncio.run(run())


@pytest.mark.parametrize('target,damaged,delay', [(4_000_000, False, 5),
                                                (4_000_000, True, 1),
                                                (5_400_000, True, 1),
                                                (2_000_000, False, 1)])
def test_partial_dip_vs_sustained_loss_vs_strong_collapse(monkeypatch, target, damaged, delay):
    clock = [100.]
    monkeypatch.setattr(ve.time, 'monotonic', lambda: clock[0])
    calls = []
    monkeypatch.setattr(ve.PresetH264, '_encode_frame', lambda self, frame, key: iter(calls.append(key) or []))
    floor = DirectFloor(6_000_000, lambda: clock[0], fast=True)
    encoder = ve.QualityNVENC(6000, QualityExperiment(enabled=True, fast_start=True), main_codec(),
                             floor_source=lambda: 0, congestion_source=floor.congested)
    encoder.codec = NS(width=1920, height=1080, framerate=Fraction(30), bit_rate=6_000_000)
    encoder._rate_changed_at = 100.
    encoder.target_bitrate = target
    for offset in (0, delay - .01, delay):
        clock[0] = 100 + offset
        floor.report(12 if damaged else 0)
        list(encoder._encode_frame(NS(width=1920), False))
        assert encoder.codec.bit_rate == (target if offset == delay else 6_000_000)
    assert encoder.rate_reconfigurations == 1 and not any(calls)


def test_recovery_reaches_ceiling_when_delta_is_at_least_ten_percent(monkeypatch):
    clock = [100.]
    monkeypatch.setattr(ve.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(ve.PresetH264, '_encode_frame', lambda *a: iter([]))
    encoder = ve.QualityNVENC(6000, QualityExperiment(enabled=True, fast_start=True), main_codec(),
                             floor_source=lambda: 6_000_000)
    encoder.codec = NS(width=1920, height=1080, framerate=Fraction(30), bit_rate=5_400_000)
    encoder._rate_changed_at = 100.
    clock[0] = 109.99
    list(encoder._encode_frame(NS(width=1920), False))
    assert encoder.codec.bit_rate == 5_400_000
    clock[0] = 110
    list(encoder._encode_frame(NS(width=1920), False))
    assert encoder.codec.bit_rate == 6_000_000 and encoder.rate_reconfigurations == 1


def test_noisy_congestion_does_not_reconfigure_eleven_times_per_minute(monkeypatch):
    clock = [100.]
    monkeypatch.setattr(ve.time, 'monotonic', lambda: clock[0])
    keys = []
    monkeypatch.setattr(ve.PresetH264, '_encode_frame', lambda self, frame, key: iter(keys.append(key) or []))
    encoder = ve.QualityNVENC(6000, QualityExperiment(enabled=True, fast_start=True), main_codec(),
                             floor_source=lambda: 0, congestion_source=lambda: True)
    encoder.codec = NS(width=1920, height=1080, framerate=Fraction(30), bit_rate=6_000_000)
    encoder._rate_changed_at = 100.
    changes = []
    for second in range(60):
        clock[0] = 100 + second
        encoder.target_bitrate = (2_000_000, 2_200_000, 2_400_000)[second % 3]
        before = encoder.codec.bit_rate
        list(encoder._encode_frame(NS(width=1920), False))
        if before != encoder.codec.bit_rate:
            changes.append(second)
        if second == 1:
            assert encoder.codec.bit_rate <= 2_400_000
    assert encoder.rate_reconfigurations <= 2 and not any(keys)
    assert all(b - a >= 5 for a, b in zip(changes, changes[1:]))


def test_mode0_noisy_video_uses_bounded_single_nals_and_decodes():
    import numpy as np
    codec = main_codec('42e01f', mode='0')
    encoder = ve.encoder_for(codec, 6000, ps5_h264=True, preset='ultrafast')
    assert isinstance(encoder, ve.SingleNalH264)
    rng = np.random.default_rng(364)
    decoder = av.CodecContext.create('h264', 'r')
    decoded = []
    for index in range(3):
        frame = av.VideoFrame.from_ndarray(rng.integers(0, 256, (720, 1280, 3), dtype=np.uint8), format='rgb24')
        frame.pts, frame.time_base = index, Fraction(1, 30)
        payloads, _ = encoder.encode(frame)
        assert payloads and all(len(p) <= ve.h264.PACKET_MAX and 1 <= (p[0] & 31) <= 23 for p in payloads)
        decoded.extend(decoder.decode(av.Packet(b''.join(b'\x00\x00\x01' + p for p in payloads))))
    assert len(decoded) == 3 and all((f.width, f.height) == (1280, 720) for f in decoded)
    with pytest.raises(ValueError, match='packetization-mode 0'):
        encoder._packetize([b'\x65' + bytes(ve.h264.PACKET_MAX)])


@pytest.mark.parametrize('fps,expected', [(30, None), (60, 'qualidade_nao_suportada')])
def test_representative_chrome_desktop_fixture(monkeypatch, fps, expected):
    # inv_D declara esta fixture reconstruída, NÃO capturada em dispositivo real.
    from pathlib import Path
    from consoleagent.h264_negotiation import enable_quality_for_connection
    from aiortc import RTCSessionDescription
    sdp = (Path(__file__).parent / 'fixtures/chrome_desktop_representative.sdp').read_text()
    async def run():
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        try:
            pc.addTransceiver('video', direction='sendonly')
            assert enable_quality_for_connection(pc, sdp, width=1920, fps=fps) == expected
            if expected is None:
                await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type='offer'))
                codec = SessionDescription.parse((await pc.createAnswer()).sdp).media[0].rtp.codecs[0]
                assert codec.payloadType == 127 and codec.parameters['profile-level-id'] == '4d0028'
        finally:
            await pc.close()
    asyncio.run(run())
