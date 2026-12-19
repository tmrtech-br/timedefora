"""Diagnóstico do repasse com mídia sintética, sem rede ou console."""
import asyncio
import logging
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import av
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from remoteplay.media import encoded_h264 as h264

SPS = b'\x00\x00\x01\x67\x42\xe0\x1f'
PPS = b'\x00\x00\x01\x68\xce'
IDR = b'\x00\x00\x01\x65\x88'
P = b'\x00\x00\x01\x41\x11'


@pytest.fixture(autouse=True)
def info(caplog):
    caplog.set_level(logging.INFO)


def messages(caplog, cause):
    return [r.getMessage() for r in caplog.records
            if r.getMessage().startswith(f'h264_repasse causa={cause} ')]


def track():
    async def recv():
        return av.VideoFrame(16, 16, 'yuv420p')
    buffer = h264.EncodedH264Buffer()
    t = buffer.make_track(lambda: None, NS(recv=recv, stop=lambda: None))
    t.configure_codec(NS(mimeType='video/H264', parameters={'profile-level-id': '42e01f'}))
    return buffer, t


@pytest.mark.parametrize('receiver,cause', [
    (None, 'sem_buffer'),
    (NS(encoded=None, _session=NS(codec='h264')), 'sem_buffer'),
    (NS(encoded=object(), _session=NS(codec='hevc')), 'codec_origem'),
    (NS(encoded=object(), _session=NS(codec='private-account')), 'codec_origem'),
])
def test_track_not_created_logs_once(receiver, cause, caplog):
    from consoleagent.links import DirectLink
    link = DirectLink()
    link.receiver = receiver
    decoded = NS()
    for _ in range(2):
        assert link.encoded_video_track(decoded) is None
    assert len(messages(caplog, cause)) == 1
    assert 'private-account' not in caplog.text


def test_negotiated_codec_without_profile_logs_once(caplog):
    _, t = track()
    for _ in range(2):
        t.configure_codec(NS(mimeType='video/H264', parameters={}))
    assert t.fallback
    assert len(messages(caplog, 'sem_profile')) == 1


@pytest.mark.parametrize('profile', ['64001f', '42e02a', '000000'])
def test_incompatible_source_logs_hex_once(profile, caplog):
    _, t = track()
    data = b'\x00\x00\x01\x67' + bytes.fromhex(profile)
    for _ in range(2):
        assert not t._compatible(data)
    rows = messages(caplog, 'perfil_nivel')
    assert len(rows) == 1
    assert f'origem={profile}' in rows[0] and 'negociado=42e01f' in rows[0]


def test_remb_insufficient_logs_values_once(monkeypatch, caplog):
    _, t = track()
    clock = [10.]
    monkeypatch.setattr(h264, 'time', NS(monotonic=lambda: clock[0]))
    t.recent_bytes.append((9., 250_000))
    t.apply_bandwidth(1_000_000)
    assert not t.fallback
    clock[0] += .5
    t.apply_bandwidth(1_000_000)
    assert t.fallback
    rows = messages(caplog, 'banda')
    assert len(rows) == 1
    assert 'origem_bps=1333333' in rows[0] and 'remb_bps=1000000' in rows[0]


@pytest.mark.parametrize('data,missing', [
    (P, ('true', 'true', 'true')),
    (SPS + PPS + P, ('true', 'false', 'false')),
    (PPS + IDR, ('false', 'true', 'false')),
    (SPS + IDR, ('false', 'false', 'true')),
])
def test_timeout_reports_missing_units_and_counts_once(data, missing, monkeypatch, caplog):
    buffer, t = track()
    clock = [t.start]
    monkeypatch.setattr(h264, 'time', NS(monotonic=lambda: clock[0]))
    async def sleep(_):
        clock[0] += 2.01
    monkeypatch.setattr(h264.asyncio, 'sleep', sleep)
    assert not buffer.push(data)
    for _ in range(2):
        assert isinstance(asyncio.run(t.recv()), av.VideoFrame)
    rows = messages(caplog, 'prazo')
    assert len(rows) == 1
    for name, value in zip(('idr', 'sps', 'pps'), missing):
        assert f'falta_{name}={value}' in rows[0]
    assert 'prazo_s=2' in rows[0]
    assert 'entraram=1' in rows[0] and 'descartados=1' in rows[0]


def test_first_successful_rtp_send_logs_once_and_preserves_feedback(caplog):
    from consoleagent.webrtc import connect_passthrough_feedback
    from aiortc.rtp import RtcpPsfbPacket, RTCP_PSFB_PLI
    _, t = track()
    sent, feedback = [], []
    async def send(data):
        if data == b'failure':
            raise ConnectionError
        sent.append(data)
    async def handle(packet):
        feedback.append(packet)
    result = NS(payloads=[b'encoded'])
    async def next_frame(codec, source_track):
        return result
    sender = NS(_ssrc=12, transport=NS(_send_rtp=send), _send_keyframe=lambda: None,
                _handle_rtcp_packet=handle, _next_encoded_frame=next_frame)
    connect_passthrough_feedback(sender, t)
    # O transporte definitivo é escolhido depois de instalar o feedback (BUNDLE).
    sender.transport = NS(_send_rtp=send)
    packet = b'\x80\x60' + bytes(6) + (12).to_bytes(4, 'big') + b'private-frame'
    async def run():
        assert await sender._next_encoded_frame(None, t) is result
        assert await sender._next_encoded_frame(None, t) is result
        assert not messages(caplog, 'ativo')
        with pytest.raises(ConnectionError):
            await sender.transport._send_rtp(b'failure')
        await sender.transport._send_rtp(packet[:8] + (13).to_bytes(4, 'big'))
        await sender.transport._send_rtp(b'\x80\xc8' + packet[2:])
        assert not messages(caplog, 'ativo')
        await sender.transport._send_rtp(packet)
        await sender.transport._send_rtp(packet)
        await sender._handle_rtcp_packet(RtcpPsfbPacket(fmt=RTCP_PSFB_PLI, ssrc=2, media_ssrc=12))
    asyncio.run(run())
    assert len(messages(caplog, 'ativo')) == 1
    assert len(sent) == 4 and len(feedback) == 1
    assert 'private-frame' not in caplog.text


def test_observer_unavailable_logs_and_keeps_fallback(monkeypatch, caplog):
    from aiortc import RTCPeerConnection
    from consoleagent import webrtc
    _, t = track()
    monkeypatch.setattr(webrtc, 'observe_sender', lambda *a, **kw: False)
    link = NS(running=True, video_fps=30, encoded_video_track=lambda decoded: t)
    async def run():
        peer = RTCPeerConnection(webrtc_configuration())
        peer.addTransceiver('video', direction='recvonly')
        hub = webrtc.WebRtcHub(ice_servers=[], audio=False, experimental_h264_passthrough=True)
        try:
            offer = await peer.createOffer()
            await hub.answer('private-console', 'private-session',
                             {'type': offer.type, 'sdp': offer.sdp}, link)
            assert t.fallback
        finally:
            await hub.close('private-console')
            for entry in hub._closing.get('private-console', ()):
                await entry['closing_task']
            await peer.close()
    asyncio.run(run())
    assert len(messages(caplog, 'observador_indisponivel')) == 1
    assert all('private-' not in r.getMessage() for r in caplog.records
               if r.getMessage().startswith('h264_repasse'))


def webrtc_configuration():
    from aiortc import RTCConfiguration
    return RTCConfiguration(iceServers=[])


def test_log_deduplication_is_per_track_and_cause(caplog):
    _, first = track()
    _, second = track()
    for t in (first, first, second, second):
        h264.log_repasse(t, 'observador_indisponivel', 'acao=recodificar')
        h264.log_repasse(t, 'sem_profile', 'acao=recodificar')
    assert len(messages(caplog, 'observador_indisponivel')) == 2
    assert len(messages(caplog, 'sem_profile')) == 2


def test_compatible_packet_preserves_bytes_and_does_not_log_fallback(caplog):
    buffer, t = track()
    assert buffer.push(SPS + PPS + IDR)
    packet = asyncio.run(t.recv())
    assert isinstance(packet, av.Packet)
    assert bytes(packet) == SPS + PPS + IDR
    assert not t.fallback
    assert len(messages(caplog, 'idr_chegada')) == 1
    assert not messages(caplog, 'banda')


def test_explicit_fallback_does_not_report_timeout(caplog):
    _, t = track()
    t.use_fallback()
    assert isinstance(asyncio.run(t.recv()), av.VideoFrame)
    assert not messages(caplog, 'prazo')


def test_remb_sufficient_keeps_passthrough(monkeypatch, caplog):
    _, t = track()
    monkeypatch.setattr(h264, 'time', NS(monotonic=lambda: 10.))
    t.recent_bytes.append((9., 125_000))
    t.apply_bandwidth(1_000_000)
    assert not t.fallback
    assert not messages(caplog, 'banda')


def test_remb_transient_and_confirmation(monkeypatch, caplog):
    _, t = track()
    clock = [10.]
    monkeypatch.setattr(h264, 'time', NS(monotonic=lambda: clock[0]))
    t.recent_bytes.append((9., 250_000))
    t.apply_bandwidth(1_000_000)
    assert not t.fallback
    clock[0] += .2
    t.apply_bandwidth(1_000_000)
    assert not t.fallback
    clock[0] += .3
    t.apply_bandwidth(1_000_000)
    assert t.fallback
    assert len(messages(caplog, 'remb')) == 3


def test_remb_recovery_resets_confirmation(monkeypatch):
    _, t = track()
    clock = [10.]
    monkeypatch.setattr(h264, 'time', NS(monotonic=lambda: clock[0]))
    t.recent_bytes.append((9., 250_000))
    t.apply_bandwidth(1_000_000)
    clock[0] += .3
    t.apply_bandwidth(4_000_000)
    clock[0] += .3
    t.apply_bandwidth(1_000_000)
    assert not t.fallback


def test_idr_request_error_is_logged_without_payload(caplog):
    _, t = track()
    t.record_idr_request('erro')
    assert 'resultado=erro' in messages(caplog, 'idr_pedido')[0]


def test_nal5_arrival_and_first_packet_timing(monkeypatch, caplog):
    buffer, t = track()
    clock = [t.start]
    monkeypatch.setattr(h264, 'time', NS(monotonic=lambda: clock[0]))
    t.record_idr_request('enviado')
    clock[0] += .125
    buffer.push(SPS + PPS + IDR)
    asyncio.run(t.recv())
    clock[0] += .025
    t.first_packet_sent()
    t.first_packet_sent()
    assert 'pedido_idr_ms=125.0' in messages(caplog, 'idr_chegada')[0]
    rows = messages(caplog, 'ativo')
    assert len(rows) == 1
    assert 'idr_pacote_ms=25.0' in rows[0]
    assert 'pedido_pacote_ms=150.0' in rows[0]


def test_confirmed_low_remb_has_deadline_without_more_feedback(monkeypatch):
    _, t = track()
    clock = [10.]
    monkeypatch.setattr(h264, 'time', NS(monotonic=lambda: clock[0]))
    t.recent_bytes.append((9., 250_000))
    t.apply_bandwidth(1_000_000)
    clock[0] += .1
    t.apply_bandwidth(1_000_000)
    assert not t.fallback
    clock[0] = 11.
    # recv must enforce the bounded wait even without another REMB.
    assert isinstance(asyncio.run(t.recv()), av.VideoFrame)
    assert t.fallback


def test_single_remb_does_not_confirm_even_after_deadline(monkeypatch):
    _, t = track()
    clock = [10.]
    monkeypatch.setattr(h264, 'time', NS(monotonic=lambda: clock[0]))
    t.recent_bytes.append((9., 250_000))
    t.apply_bandwidth(1_000_000)
    t._check_bandwidth(11.)
    assert not t.fallback


def test_nal5_logged_even_without_parameter_sets(caplog):
    buffer, t = track()
    t.record_idr_request('enviado')
    assert not buffer.push(IDR)
    assert 'nal=5' in messages(caplog, 'idr_chegada')[0]


@pytest.mark.parametrize('result', ['enviado', 'ignorado', 'erro'])
def test_actual_idr_dispatch_result(monkeypatch, caplog, result):
    from consoleagent.links import DirectLink
    from remoteplay.media import idr
    queued = []
    def send(_):
        if result == 'erro':
            raise RuntimeError('private-payload')
    monkeypatch.setattr(idr, 'send_idr_request', send)
    buffer, _ = track()
    receiver = NS(encoded=buffer, last_idr_request=float('-inf'),
                  _session=NS(codec='h264', stream=object(), is_stopped=result == 'ignorado'))
    link = DirectLink(experimental_h264_passthrough=True)
    link.receiver = receiver
    link._loop = NS(is_running=lambda: True, call_soon_threadsafe=queued.append)
    t = link.encoded_video_track(NS(stop=lambda: None))
    t.request_keyframe()
    assert not messages(caplog, 'idr_pedido')
    queued.pop()()
    assert f'resultado={result}' in messages(caplog, 'idr_pedido')[0]
    assert 'private-payload' not in caplog.text


def test_stale_single_remb_is_not_confirmation(monkeypatch):
    _, t = track()
    clock = [10.]
    monkeypatch.setattr(h264, 'time', NS(monotonic=lambda: clock[0]))
    t.recent_bytes.append((9., 250_000))
    t.apply_bandwidth(1_000_000)
    clock[0] = 12.
    t.recent_bytes.append((11., 250_000))
    t.apply_bandwidth(1_000_000)
    assert not t.fallback


@pytest.fixture(params=[5.0, 1_000_005.0], ids=['low-uptime', 'high-uptime'])
def h264_clock(request, monkeypatch):
    """One clock for buffer/track, installed before creation; no host uptime input.

    Integer epochs keep exact deadline assertions independent of float rounding.
    Patch only this module's clock so asyncio keeps its running event-loop clock.
    """
    clock = [request.param]
    monkeypatch.setattr(h264, 'time', NS(monotonic=lambda: clock[0]))
    return clock


def tolerant_track(h264_clock):
    buffer, t = track()
    t.configure_tolerance(True)
    return buffer, t, h264_clock


def bandwidth(t, clock, at, remb=1_000_000, source=2_000_000):
    clock[0] = at
    t.recent_bytes.clear()
    t.recent_bytes.append((at - 1, source / 8))
    t.apply_bandwidth(remb)


def test_tolerant_short_then_long_low(h264_clock):
    _, t, clock = tolerant_track(h264_clock)
    start = clock[0]
    for dt in (0, .5, 1, 1.5, 2, 2.9):
        bandwidth(t, clock, start + dt)
        assert not t.fallback
    bandwidth(t, clock, start + 3)
    assert t.fallback


@pytest.mark.parametrize('cause,count', [('perda', 1), ('nack', 2), ('pli', 2), ('fila', 1)])
def test_tolerant_damage_requires_current_low(h264_clock, cause, count):
    _, t, clock = tolerant_track(h264_clock)
    for _ in range(count):
        t.report_damage(cause)
    bandwidth(t, clock, clock[0], remb=4_000_000)
    assert not t.fallback
    bandwidth(t, clock, clock[0] + .1)
    for _ in range(count):
        t.report_damage(cause)
    assert t.fallback


def test_recoded_series_delays_sustained_fallback_and_preserves_disabled_policy(h264_clock):
    """Replay policy snapshots, not link capacity: recoded session (~3.8 Mbps).

    REMB follows our sent rate. Its four ~3 Mbps periods last roughly 14, 8,
    47 and 11 seconds; none proves capacity for an 8 Mbps console stream.
    Check short episodes with source > REMB*1.15 (<3 s), delayed sustained fallback,
    and parity between the default legacy policy and the explicit off switch.
    """
    import json
    rows = json.loads((Path(__file__).resolve().parent / 'fixtures' /
                       'remb-serie-teste-0612.json').read_text())['linhas']
    assert len(rows) == 2925
    _, old = track()
    _, disabled = track()
    disabled.configure_tolerance(False)
    _, new, clock = tolerant_track(h264_clock)
    offset = clock[0]
    old_drop = new_drop = None
    for at, remb, source in rows:
        if source is None:
            continue
        for t in (old, disabled, new):
            bandwidth(t, clock, offset + at, remb, source)
        assert disabled.fallback == old.fallback
        # All earlier insufficient-bandwidth episodes in this replay are <3 s.
        if at < 363.797:
            assert not new.fallback
        if old.fallback and old_drop is None:
            old_drop = at
        if new.fallback and new_drop is None:
            new_drop = at
    assert old_drop == pytest.approx(364.422)
    assert old_drop < new_drop
    assert new_drop == pytest.approx(366.969)


def test_tolerant_recovery_requires_stability_cooldown_and_fresh_idr(h264_clock):
    buffer, t, clock = tolerant_track(h264_clock)
    start = clock[0]
    for dt in range(4):
        bandwidth(t, clock, start + dt)
    assert t.fallback
    for dt in range(4, 34):
        bandwidth(t, clock, start + dt, remb=4_000_000)
        assert t.fallback
    # Recovery is armed only after 30 seconds in fallback and fresh feedback.
    asyncio.run(t.recv())
    assert t.fallback
    buffer.push(SPS + PPS + P, arrival=clock[0])
    assert isinstance(asyncio.run(t.recv()), av.VideoFrame)
    buffer.push(SPS + PPS + IDR, arrival=clock[0])
    result = asyncio.run(t.recv())
    assert isinstance(result, av.Packet)
    assert not t.fallback
    assert t.fallback_count == t.recovery_count == 1


def test_tolerant_stopped_state_ignores_feedback(h264_clock):
    _, t, clock = tolerant_track(h264_clock)
    t.stop()
    for dt in range(10):
        bandwidth(t, clock, clock[0] + dt)
        t.report_damage('perda')
    assert not t.fallback
    from aiortc.mediastreams import MediaStreamError
    with pytest.raises(MediaStreamError):
        asyncio.run(t.recv())


@pytest.mark.parametrize('value', ['1', '0', 'null', '"true"', '[]'])
def test_tolerance_config_strict_boolean(tmp_path, value):
    from consoleagent.config import load, ConfigError
    path = tmp_path / 'config.json'
    path.write_text('{"api_url":"x","agent_token":"x","api_to_agent_token":"x",'
                    f'"video_h264_passthrough_tolerant_enabled":{value}}}')
    with pytest.raises(ConfigError, match='video_h264_passthrough_tolerant_enabled'):
        load(path)


def test_tolerance_default_off():
    from consoleagent.config import AgentConfig
    from consoleagent.webrtc import WebRtcHub
    assert AgentConfig('', '', '').video_h264_passthrough_tolerant_enabled is False
    assert WebRtcHub().video_h264_passthrough_tolerant_enabled is False
    assert AgentConfig('', '', '').experimental_h264_passthrough is False


@pytest.mark.parametrize('value', [True, None, '3', 2.9, float('nan'), float('inf')])
def test_tolerance_window_validation(h264_clock, value):
    _, t, _ = tolerant_track(h264_clock)
    with pytest.raises(ValueError):
        t.configure_tolerance(True, value)


def recover(buffer, t, clock):
    start = clock[0]
    for dt in range(31):
        bandwidth(t, clock, start + dt, remb=4_000_000)
    asyncio.run(t.recv())
    assert t.fallback
    assert buffer.push(SPS + PPS + IDR, arrival=clock[0])
    packet = asyncio.run(t.recv())
    assert isinstance(packet, av.Packet)
    assert not t.fallback
    return packet


@pytest.mark.parametrize('cause,count', [('perda', 1), ('nack', 2), ('pli', 2), ('fila', 1)])
def test_damage_one_second_after_recovery_bypasses_cooldown(h264_clock, cause, count):
    buffer, t, clock = tolerant_track(h264_clock)
    t.use_fallback('banda_persistente')
    recover(buffer, t, clock)
    bandwidth(t, clock, clock[0] + 1)
    for _ in range(count):
        t.report_damage(cause)
    assert t.fallback and t.fallback_count == 2


def test_persistent_low_five_seconds_after_recovery_waits_for_cooldown(h264_clock):
    buffer, t, clock = tolerant_track(h264_clock)
    t.use_fallback('banda_persistente')
    recover(buffer, t, clock)
    start = clock[0]
    for dt in range(1, 31):
        bandwidth(t, clock, start + dt)
        if dt < 30:
            assert not t.fallback
    assert t.fallback and t.fallback_count == 2


def prepare_recovery_requests(h264_clock):
    buffer, t, clock = tolerant_track(h264_clock)
    requests = []
    t.request_keyframe = lambda: requests.append(clock[0])
    t.use_fallback('banda_persistente')
    start = clock[0]
    for dt in range(31):
        bandwidth(t, clock, start + dt, remb=4_000_000)
    asyncio.run(t.recv())
    assert len(requests) == 1 and t.fallback
    return buffer, t, clock, requests


def recovery_tick(buffer, t, clock, at):
    # Feed fresh source and REMB snapshots; missing IDR must not imply stability loss.
    buffer._source_bytes.clear()
    bandwidth(t, clock, at, remb=4_000_000)
    return asyncio.run(t.recv())


def test_recovery_rearms_after_missing_or_invalid_idr_then_returns(h264_clock):
    buffer, t, clock, requests = prepare_recovery_requests(h264_clock)
    start = clock[0]
    # An old IDR followed by P frames exercises the non-IDR path after rejection.
    assert buffer.push(SPS + PPS + IDR, arrival=start - 1)
    for dt in (.5, 1, 1.5, 1.99):
        buffer.push(P, arrival=clock[0])
        assert isinstance(recovery_tick(buffer, t, clock, start + dt), av.VideoFrame)
        assert len(requests) == 1
    recovery_tick(buffer, t, clock, start + 2)
    assert requests == [start, start + 2]
    assert buffer._needs_idr
    assert buffer.push(IDR, arrival=clock[0])
    assert isinstance(asyncio.run(t.recv()), av.Packet)
    assert not t.fallback


def test_recovery_idr_attempt_budget_requires_new_stable_window(h264_clock):
    buffer, t, clock, requests = prepare_recovery_requests(h264_clock)
    start = clock[0]
    for step in range(1, 13):
        recovery_tick(buffer, t, clock, start + step * .5)
    assert requests == [start, start + 2, start + 4]
    assert t.recovery_armed is None and t.recovery_since is None and t.fallback
    for step in range(1, 21):
        recovery_tick(buffer, t, clock, start + 6 + step * .5)
        assert len(requests) == 3
    recovery_tick(buffer, t, clock, start + 16.5)
    assert len(requests) == 4


@pytest.mark.parametrize('n8', [False, True])
def test_tolerance_cooldown_and_third_fallback_permanent(h264_clock, n8):
    buffer, t, clock = tolerant_track(h264_clock)
    t.configure_n8_remb(n8, ceiling_bps=10_000_000)
    last_pts = -1
    for number in range(1, 4):
        start = clock[0]
        for dt in range(31):
            bandwidth(t, clock, start + dt)
            if number > 1 and dt < 30:
                assert not t.fallback
        assert t.fallback and t.fallback_count == number
        if number < 3:
            packet = recover(buffer, t, clock)
            assert packet.pts > last_pts
            last_pts = packet.pts
            buffer._source_bytes.clear()
    assert not t.recoverable
    for dt in range(40):
        bandwidth(t, clock, clock[0] + dt, remb=4_000_000)
        buffer.push(SPS + PPS + IDR, arrival=clock[0])
        assert isinstance(asyncio.run(t.recv()), av.VideoFrame)
    assert t.recovery_count == 2


def test_tolerance_no_recovery_before_ten_seconds_or_after_feedback_gap(h264_clock):
    buffer, t, clock = tolerant_track(h264_clock)
    t.use_fallback('banda_persistente')
    clock[0] += 31
    start = clock[0]
    for dt in range(10):
        bandwidth(t, clock, start + dt, remb=4_000_000)
        asyncio.run(t.recv())
        assert t.fallback and t.recovery_armed is None
    clock[0] += 2
    asyncio.run(t.recv())
    assert t.recovery_since is None
    bandwidth(t, clock, clock[0], remb=4_000_000)
    buffer.push(SPS + PPS + IDR, arrival=clock[0])
    assert isinstance(asyncio.run(t.recv()), av.VideoFrame)


def test_tolerance_missing_remb_is_not_persistent_low(h264_clock):
    _, t, clock = tolerant_track(h264_clock)
    bandwidth(t, clock, clock[0])
    t._check_bandwidth(clock[0] + 4)
    assert not t.fallback


def test_tolerance_state_is_serialized_between_threads(h264_clock):
    from concurrent.futures import ThreadPoolExecutor
    _, t, clock = tolerant_track(h264_clock)
    bandwidth(t, clock, clock[0])
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(lambda _: t.report_damage('perda'), range(200)))
        list(executor.map(lambda _: t.use_fallback('banda_persistente'), range(200)))
    assert t.fallback and t.fallback_count == 1
    t.stop()
    t.use_fallback('banda_persistente')
    assert t.fallback_count == 1 and not t.recoverable


@pytest.mark.parametrize('kind', ['rr', 'nack', 'pli'])
def test_tolerance_rtcp_filters_other_ssrc_and_keeps_original_handler(h264_clock, kind):
    from consoleagent.webrtc import connect_passthrough_feedback
    from aiortc.rtp import (RtcpRrPacket, RtcpReceiverInfo, RtcpRtpfbPacket,
                           RtcpPsfbPacket, RTCP_RTPFB_NACK, RTCP_PSFB_PLI)
    _, t, clock = tolerant_track(h264_clock)
    handled = []
    async def handle(packet):
        handled.append(packet)
    sender = NS(_ssrc=12, _handle_rtcp_packet=handle, _send_keyframe=lambda: None)
    connect_passthrough_feedback(sender, t)
    bandwidth(t, clock, clock[0])
    def packet(ssrc):
        if kind == 'rr':
            return RtcpRrPacket(ssrc=2, reports=[RtcpReceiverInfo(ssrc, 1, 1, 1, 0, 0, 0)])
        if kind == 'nack':
            return RtcpRtpfbPacket(RTCP_RTPFB_NACK, 2, ssrc, [1])
        return RtcpPsfbPacket(RTCP_PSFB_PLI, 2, ssrc)
    async def run():
        for _ in range(2):
            await sender._handle_rtcp_packet(packet(13))
        assert not t.fallback
        for _ in range(2):
            await sender._handle_rtcp_packet(packet(12))
    asyncio.run(run())
    assert t.fallback and len(handled) == 4


def test_real_sender_packet_frame_packet_frame_decodes_without_corruption(h264_clock):
    from aiortc import RTCPeerConnection, RTCConfiguration
    from aiortc.codecs.h264 import h264_depayload
    from consoleagent.media_telemetry import VideoTelemetry, observe_sender
    from consoleagent.video_encoder import MainH264, encoder_for
    from consoleagent.webrtc import connect_passthrough_feedback
    from aiortc.rtcrtpparameters import RTCRtpCodecParameters

    def picture(value):
        frame = av.VideoFrame(64, 64, 'yuv420p')
        for index, plane in enumerate(frame.planes):
            plane.update(bytes([value if index == 0 else 128]) * plane.buffer_size)
        return frame

    async def decoded():
        return picture(128)

    codec = RTCRtpCodecParameters(mimeType='video/H264', clockRate=90000,
                                  payloadType=102, parameters={'profile-level-id': '4d4028'})
    source_encoder = MainH264(6000, 'ultrafast')
    source = b''.join(b'\x00\x00\x01' + unit
                      for unit in source_encoder._encode_frame(picture(64), True))
    buffer = h264.EncodedH264Buffer()
    requests = []
    t = buffer.make_track(lambda: requests.append(1), NS(recv=decoded, stop=lambda: None))
    t.configure_tolerance(True)
    clock = h264_clock
    # Binary fractions exercise sub-frame PTS without rounding exact deadlines.
    clock[0] += 1 / 64
    decoder = av.CodecContext.create('h264', 'r')
    timestamps, pixels = [], []

    async def run():
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        try:
            sender = pc.addTrack(t)
            assert observe_sender(sender, VideoTelemetry(), lambda c:
                                  encoder_for(c, 6000, preset='ultrafast', experimental_main=True))
            connect_passthrough_feedback(sender, t)
            async def receive():
                result = await sender._next_encoded_frame(codec, t)
                timestamps.append(result.timestamp)
                packet = av.Packet(b''.join(h264_depayload(p) for p in result.payloads))
                frames = decoder.decode(packet)
                assert len(frames) == 1
                pixels.append(frames[0].to_ndarray(format='yuv420p')[0, 0])
            assert buffer.push(source, arrival=clock[0])
            await receive()
            t.use_fallback('banda_persistente')
            clock[0] += 1 / 32
            await receive()
            start = clock[0]
            for dt in range(31):
                buffer._source_bytes.clear()
                bandwidth(t, clock, start + dt, remb=4_000_000)
            await receive()  # Arms recovery, still a decoded frame.
            assert requests
            clock[0] += 1 / 32
            assert buffer.push(source, arrival=clock[0])
            await receive()
            assert not t.fallback
            clock[0] += 1 / 32
            t.use_fallback('banda_persistente')
            await receive()  # Encoder must emit IDR despite its old reference state.
            assert pixels == [64, 128, 128, 64, 128]
            assert all(b > a for a, b in zip(timestamps, timestamps[1:]))
            assert timestamps[-1] - timestamps[-2] <= 6000
        finally:
            await pc.close()
    asyncio.run(run())


def test_tolerance_configurable_low_window(h264_clock):
    _, t, clock = tolerant_track(h264_clock)
    t.configure_tolerance(True, 5)
    start = clock[0]
    for dt in range(5):
        bandwidth(t, clock, start + dt)
        assert not t.fallback
    bandwidth(t, clock, start + 5)
    assert t.fallback


def test_tolerance_queue_age_growth_is_damage(h264_clock):
    buffer, t, clock = tolerant_track(h264_clock)
    assert buffer.push(SPS + PPS + IDR, arrival=clock[0] - .2)
    bandwidth(t, clock, clock[0])
    assert isinstance(asyncio.run(t.recv()), av.VideoFrame)
    assert t.fallback_count == 1


def test_tolerance_recovery_discards_cached_idr_and_stale_idr(h264_clock):
    buffer, t, clock = tolerant_track(h264_clock)
    t.use_fallback('banda_persistente')
    start = clock[0]
    for dt in range(31):
        bandwidth(t, clock, start + dt, remb=4_000_000)
    assert buffer.push(SPS + PPS + IDR, arrival=clock[0])
    assert isinstance(asyncio.run(t.recv()), av.VideoFrame)
    assert t.fallback
    assert buffer.push(IDR, arrival=clock[0] - 1)
    assert isinstance(asyncio.run(t.recv()), av.VideoFrame)
    assert t.fallback
    assert buffer.push(IDR, arrival=clock[0])
    assert isinstance(asyncio.run(t.recv()), av.Packet)
    assert not t.fallback


def test_tolerance_damage_interrupts_recovery_and_explicit_fallback_is_permanent(h264_clock):
    _, t, clock = tolerant_track(h264_clock)
    t.use_fallback('banda_persistente')
    start = clock[0]
    for dt in range(12):
        bandwidth(t, clock, start + dt, remb=4_000_000)
    assert t.recovery_since is not None
    t.report_damage('perda')
    assert t.recovery_since is None
    t.use_fallback()
    assert not t.recoverable


def test_tolerance_logging_requires_diagnostics_and_counts_every_transition(h264_clock, caplog):
    _, t, _ = tolerant_track(h264_clock)
    t.use_fallback('banda_persistente')
    assert not messages(caplog, 'banda_persistente')
    _, t, _ = tolerant_track(h264_clock)
    t.video_diagnostics = NS()
    t.use_fallback('banda_persistente')
    rows = messages(caplog, 'banda_persistente')
    assert len(rows) == 1 and 'quedas=1 voltas=0' in rows[0]
    assert 'duracao_modo_s=' in rows[0]


def test_tolerance_stop_during_decoded_recv_discards_frame(monkeypatch):
    from aiortc.mediastreams import MediaStreamError
    buffer = h264.EncodedH264Buffer()
    async def run():
        started, finish = asyncio.Event(), asyncio.Event()
        async def decoded():
            started.set()
            await finish.wait()
            return av.VideoFrame(16, 16, 'yuv420p')
        requests = []
        t = buffer.make_track(lambda: requests.append(1), NS(recv=decoded, stop=lambda: None))
        t.configure_tolerance(True)
        t.use_fallback('banda_persistente')
        pending = asyncio.create_task(t.recv())
        await started.wait()
        t.stop()
        t.request_keyframe()
        finish.set()
        with pytest.raises(MediaStreamError):
            await pending
        assert not requests  # Fallback alone must not inject source keyframes.
    asyncio.run(run())


@pytest.mark.parametrize('enabled', [False, True])
def test_sender_timestamp_rounding_guard_only_when_tolerant(monkeypatch, enabled):
    from consoleagent.webrtc import connect_passthrough_feedback
    _, t = track()
    t.configure_tolerance(enabled)
    values = iter((3000, 2999, 6000))
    async def frame(codec, source_track):
        return NS(payloads=[b'payload'], timestamp=next(values))
    async def handle(packet):
        pass
    sender = NS(_ssrc=12, _handle_rtcp_packet=handle, _send_keyframe=lambda: None,
                _next_encoded_frame=frame, transport=NS(_send_rtp=handle))
    connect_passthrough_feedback(sender, t)
    async def run():
        return [(await sender._next_encoded_frame(None, t)).timestamp for _ in range(3)]
    assert asyncio.run(run()) == ([3000, 3001, 6000] if enabled else [3000, 2999, 6000])


@pytest.mark.parametrize('enabled', [False, True])
def test_n8_slow_remb_ramp_is_bounded(h264_clock, enabled):
    _, t, clock = tolerant_track(h264_clock)
    t.configure_n8_remb(enabled, grace_seconds=25, growth_seconds=2, ceiling_bps=10_000_000)
    start = clock[0]
    for i in range(113):
        bandwidth(t, clock, start + i * .25, remb=1_000_000 + i * 15_000, source=8_500_000)
        if i == 12:
            assert t.fallback is (not enabled)
        if enabled and i < 112:
            assert not t.fallback
    assert t.fallback  # 25 s grace + original 3 s persistence; growth cannot renew grace.


@pytest.mark.parametrize('cause,count', [('perda', 1), ('fila', 1), ('pli', 3), ('nack', 3)])
def test_n8_ramp_damage_is_immediate(h264_clock, cause, count):
    _, t, clock = tolerant_track(h264_clock)
    t.configure_n8_remb(True, ceiling_bps=10_000_000)
    bandwidth(t, clock, clock[0], source=8_500_000)
    bandwidth(t, clock, clock[0] + .25, remb=1_015_000, source=8_500_000)
    for _ in range(count):
        t.report_damage(cause)
    assert t.fallback


@pytest.mark.parametrize('enabled', [False, True])
def test_n8_capped_remb_recovers_with_fresh_idr(h264_clock, enabled):
    buffer, t, clock = tolerant_track(h264_clock)
    t.configure_n8_remb(enabled, ceiling_bps=10_000_000)
    start = clock[0]
    t.use_fallback('dano')
    for dt in range(31):
        bandwidth(t, clock, start + dt, remb=10_000_000, source=8_500_000)
    if not enabled:
        assert t.recovery_since is None
        return
    assert t.recovery_since == start
    asyncio.run(t.recv())
    buffer.push(SPS + PPS + IDR, arrival=clock[0])
    assert isinstance(asyncio.run(t.recv()), av.Packet)
    assert not t.fallback


@pytest.mark.parametrize('growing_until', [0, 2])
def test_n8_constant_or_stalled_remb_falls_back(h264_clock, growing_until):
    _, t, clock = tolerant_track(h264_clock)
    t.configure_n8_remb(True, ceiling_bps=10_000_000)
    start = clock[0]
    for i in range(33):
        bandwidth(t, clock, start + i * .25,
                  remb=1_000_000 + min(i * .25, growing_until) * 60_000, source=8_500_000)
    assert t.fallback


@pytest.mark.parametrize('field,value', [
    ('n8_remb_ramp_enabled', 'true'), ('n8_remb_ramp_enabled', 1),
    ('n8_remb_grace_seconds', 0), ('n8_remb_grace_seconds', 61),
    ('n8_remb_growth_seconds', True), ('n8_remb_growth_seconds', float('nan'))])
def test_n8_config_rejects_invalid_values(tmp_path, field, value):
    import json
    from consoleagent.config import load, ConfigError
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(dict(api_url='offline', agent_token='synthetic',
                                   api_to_agent_token='synthetic', **{field: value})))
    with pytest.raises(ConfigError, match=field):
        load(path)


@pytest.mark.parametrize('grace,expected_fallback', [(30, True), (60, False)])
def test_n8_b720_r2_recorded_remb_replay(h264_clock, grace, expected_fallback):
    """Numeric samples only, from B720-r2; includes the recv tick that triggered fallback."""
    import csv
    _, t, clock = tolerant_track(h264_clock)
    t.configure_n8_remb(True, grace_seconds=grace, growth_seconds=2,
                        ceiling_bps=10_000_000)
    start = clock[0]
    rows = list(csv.DictReader((Path(__file__).parent / 'fixtures' /
                              'n8_b720_r2_remb.csv').open(encoding='utf-8')))
    checked = False
    for row in rows:
        at = float(row['elapsed_seconds'])
        if at > 41.953 and not checked:
            clock[0] = start + 41.953
            t._check_bandwidth(clock[0])
            assert t.fallback is expected_fallback
            assert t.ramp_since == pytest.approx(start + 8.953)
            assert clock[0] - t.remb_growth_at == pytest.approx(.234)
            checked = True
        bandwidth(t, clock, start + at, remb=int(row['remb_bps']),
                  source=int(row['source_bps']))
    assert checked
    assert t.fallback is expected_fallback


@pytest.mark.parametrize('cause,count', [('perda', 1), ('fila', 1), ('pli', 3), ('nack', 3)])
def test_n8_extended_grace_damage_after_thirty_seconds(h264_clock, cause, count):
    _, t, clock = tolerant_track(h264_clock)
    t.configure_n8_remb(True, grace_seconds=60, ceiling_bps=10_000_000)
    start = clock[0]
    for i in range(181):
        bandwidth(t, clock, start + i * .25,
                  remb=1_000_000 + i * 15_000, source=8_500_000)
    assert not t.fallback
    for _ in range(count):
        t.report_damage(cause)
    assert t.fallback


def test_n8_extended_grace_does_not_renew_indefinitely(h264_clock):
    _, t, clock = tolerant_track(h264_clock)
    t.configure_n8_remb(True, grace_seconds=60, ceiling_bps=10_000_000)
    start = clock[0]
    for i in range(253):
        bandwidth(t, clock, start + i * .25,
                  remb=1_000_000 + i * 15_000, source=8_500_000)
        if i < 252:
            assert not t.fallback
    assert t.fallback  # 60 s + original 3 s confirmation.


@pytest.mark.parametrize('seconds', [30, 31, 60])
def test_n8_config_accepts_extended_grace(tmp_path, seconds):
    import json
    from consoleagent.config import load
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(dict(api_url='offline', agent_token='synthetic',
        api_to_agent_token='synthetic', n8_remb_grace_seconds=seconds)))
    cfg = load(path)
    assert cfg.n8_remb_grace_seconds == seconds
    assert cfg.n8_remb_ramp_enabled is False


@pytest.mark.parametrize('kwargs', [dict(grace_seconds=61), dict(grace_seconds=True),
    dict(grace_seconds=float('inf')), dict(growth_seconds=31)])
def test_n8_track_rejects_invalid_grace_or_growth(h264_clock, kwargs):
    _, t, _ = tolerant_track(h264_clock)
    with pytest.raises(ValueError):
        t.configure_n8_remb(True, ceiling_bps=10_000_000, **kwargs)



def test_n8_remb_flaps_do_not_renew_low_episode_grace(h264_clock):
    _, t, clock = tolerant_track(h264_clock)
    t.configure_n8_remb(True, grace_seconds=60, ceiling_bps=10_000_000)
    start = clock[0]
    # The bound is per insufficient-bandwidth episode; growth/decline while low cannot renew it.
    for i in range(253):
        bandwidth(t, clock, start + i * .25,
                  remb=1_000_000 if i % 2 == 0 else 2_000_000, source=8_500_000)
        assert t.ramp_since == start
        if i < 252:
            assert not t.fallback
    assert t.fallback
    assert clock[0] - t.ramp_since == 63


def test_n8_ceiling_below_source_recovers_at_most_twice(h264_clock):
    buffer, t, clock = tolerant_track(h264_clock)
    t.configure_n8_remb(True, ceiling_bps=6_000_000)
    for number in range(1, 4):
        t.use_fallback('dano')
        assert t.fallback_count == number
        start = clock[0]
        for dt in range(31):
            # min(8.5 Mbps * 1.3, 6 Mbps) admits recovery despite REMB below source.
            bandwidth(t, clock, start + dt, remb=6_000_000, source=8_500_000)
            if dt < 30 or number == 3:
                assert t._recovery_packet(clock[0]) is None
                assert t.fallback
        if number < 3:
            asyncio.run(t.recv())  # Arm recovery; require a new IDR.
            assert t.fallback
            assert buffer.push(SPS + PPS + IDR, arrival=clock[0])
            assert isinstance(asyncio.run(t.recv()), av.Packet)
            assert not t.fallback
            assert t.recovery_count == number
            buffer._source_bytes.clear()
        else:
            assert not t.recoverable
            assert t.recovery_since is None
            assert t.recovery_count == 2
            assert buffer.push(SPS + PPS + IDR, arrival=clock[0])
            assert isinstance(asyncio.run(t.recv()), av.VideoFrame)
            assert t.fallback


def test_n12_sem_tolerancia_recebe_feedback_e_recupera_idr(h264_clock):
    buffer, t = track()
    t.n12_policy_enabled = True
    t.n12_recovery_ready = True
    assert not t.tolerant_enabled
    t.use_fallback('n12_rede')
    start = h264_clock[0]
    for dt in range(31):
        bandwidth(t, h264_clock, start + dt, remb=4_000_000)
    assert t.bandwidth_samples and t.recovery_since is not None
    asyncio.run(t.recv())
    buffer.push(SPS + PPS + IDR, arrival=h264_clock[0])
    assert isinstance(asyncio.run(t.recv()), av.Packet)
    assert not t.fallback
