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
