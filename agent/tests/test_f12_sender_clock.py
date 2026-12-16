"""F1.2: tratamento RTCP real com relógios sintéticos determinísticos.

Não mede nem comprova o relógio real do Windows. O A/B físico no Windows real
segue pendente de autorização e coleta; estes testes não substituem essa prova.
"""
import asyncio
import math
from types import SimpleNamespace

import aiortc
import pytest
from aiortc import RTCConfiguration, RTCPeerConnection, VideoStreamTrack
from aiortc.rtp import RtcpReceiverInfo, RtcpRrPacket

from consoleagent.sender_clock import attach_sender_clock
from consoleagent.video_quality import DirectFloor
from consoleagent.media_telemetry import VideoDiagnostics, VideoTelemetry, observe_network
from test_h264_main import no_network  # noqa: F401


def rr(sender, dlsr):
    return RtcpRrPacket(ssrc=1, reports=[RtcpReceiverInfo(
        ssrc=sender._ssrc, fraction_lost=0, packets_lost=0,
        highest_sequence=10, jitter=0, lsr=123, dlsr=dlsr)])


def test_clean_route_quantized_windows_clock(monkeypatch, record_testsuite_property):
    """Simula os degraus de 15,625 ms; não mede monotonic/QPC do host real."""
    async def run():
        import aiortc.rtcrtpsender as module
        clock = [100.0]
        coarse = lambda: math.floor(clock[0] * 64) / 64
        monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=coarse))
        monkeypatch.setattr('consoleagent.sender_clock.time.perf_counter', lambda: clock[0])
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        enabled = pc.addTrack(VideoStreamTrack())
        legacy = pc.addTransceiver('video').sender
        assert attach_sender_clock(enabled, True)
        assert not attach_sender_clock(legacy, False)
        floors = [DirectFloor(6_000_000, now=lambda: clock[0], fast=True) for _ in range(2)]
        counts = [0, 0]
        negatives = [0, 0]
        raw = []
        diagnostics = VideoDiagnostics()
        metrics = VideoTelemetry()
        def raw_rtt(value):
            raw.append(value)
            diagnostics.raw_rtt(value)
        metrics.diagnostics = SimpleNamespace(raw_rtt=raw_rtt)
        floors[0].on_zero = diagnostics.floor_zero
        observe_network(enabled, metrics)
        try:
            for i in range(1200):
                clock[0] = 100 + i * 1.0001
                for sender, now in ((enabled, lambda: clock[0]), (legacy, coarse)):
                    sender._RTCRtpSender__codec = SimpleNamespace(clockRate=90000)
                    sender._RTCRtpSender__lsr = 123
                    sender._RTCRtpSender__lsr_time = now()
                clock[0] += .008
                for n, sender in enumerate((enabled, legacy)):
                    await sender._handle_rtcp_packet(rr(sender, int(.005 * 65536)))
                    rtt = sender._RTCRtpSender__rtt
                    negatives[n] += rtt < 0
                    floors[n].report(0)
                    counts[n] += floors[n].value('direto', rtt) > 0
            assert negatives[0] == 0
            assert counts[0] / 1200 >= .95
            assert len(raw) == 1200
            assert all(.003 <= value <= .0031 for value in raw)
            assert negatives[1] > 0  # reprodução do bug sem shim
            assert counts[1] / 1200 < .95
            row = diagnostics.snapshot()
            assert row.get('rtt_invalid_negative', 0) == 0
            assert row.get('floor_zero_no_rtt', 0) == 0
            record_testsuite_property('shim_floor_samples', counts[0])
            record_testsuite_property('legacy_floor_samples', counts[1])
            record_testsuite_property('legacy_negative_rtt', negatives[1])
        finally:
            await pc.close()
    asyncio.run(run())


def test_invalid_dlsr_preserves_unknown_and_previous_rtt(monkeypatch):
    monkeypatch.setattr('consoleagent.sender_clock.time.perf_counter', lambda: 10.0)
    async def run():
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        sender = pc.addTrack(VideoStreamTrack())
        assert attach_sender_clock(sender, True)
        sender._RTCRtpSender__codec = SimpleNamespace(clockRate=90000)
        sender._RTCRtpSender__lsr = 123
        sender._RTCRtpSender__lsr_time = 9.9
        packet = rr(sender, 65536)
        try:
            for previous in (None, .025):
                sender._RTCRtpSender__rtt = previous
                await sender._handle_rtcp_packet(packet)
                assert sender._RTCRtpSender__rtt == previous
                stats = await sender.getStats()
                inbound = next(s for s in stats.values() if s.type == 'remote-inbound-rtp')
                assert inbound.roundTripTime == previous
                assert inbound.packetsLost == 0
                assert packet.reports[0].dlsr == 65536
        finally:
            await pc.close()
    asyncio.run(run())


def test_rtp_sr_share_clock_and_started_sender_is_untouched(monkeypatch):
    monkeypatch.setattr('consoleagent.sender_clock.time.perf_counter', lambda: 500.0)
    async def run():
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        sender = pc.addTrack(VideoStreamTrack())
        late = pc.addTransceiver('video').sender
        late._RTCRtpSender__started = True
        before = dict(late.__dict__)
        assert not attach_sender_clock(late, True)
        assert late.__dict__ == before
        late._RTCRtpSender__started = False
        assert attach_sender_clock(sender, True)
        assert attach_sender_clock(sender, True)  # idempotente
        assert sender._run_rtp.__func__.__globals__['time'].monotonic() == 500
        sender._RTCRtpSender__rtp_time = 499.5
        sender._RTCRtpSender__rtp_clock_rate = 90000
        sender._RTCRtpSender__rtp_timestamp = 1000
        sender._RTCRtpSender__packet_count = 1
        sent = []
        async def send(packets):
            sent.extend(packets)
        calls = [0]
        async def sleep(_):
            calls[0] += 1
            if calls[0] > 1:
                raise asyncio.CancelledError
        sender._send_rtcp = send
        sender._run_rtcp.__func__.__globals__['asyncio'] = SimpleNamespace(sleep=sleep, CancelledError=asyncio.CancelledError)
        try:
            await sender._run_rtcp()
            assert sent[0].sender_info.rtp_timestamp == 46000
            assert sender._RTCRtpSender__lsr_time == 500
        finally:
            await pc.close()
    asyncio.run(run())


@pytest.mark.parametrize('value', [True, False, 'true', 1, None])
def test_local_flag_is_strict_boolean(tmp_path, value):
    import json
    from consoleagent.config import load, ConfigError
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(dict(api_url='http://localhost', agent_token='test',
        api_to_agent_token='test', consoles={'PS5-test': {'sender_perf_counter_enabled': value}})))
    if type(value) is bool:
        assert load(path).consoles['PS5-test']['sender_perf_counter_enabled'] is value
    else:
        with pytest.raises(ConfigError, match='sender_perf_counter_enabled'):
            load(path)


@pytest.mark.parametrize('flag', [True, False])
def test_hub_installs_before_observers_only_when_enabled(monkeypatch, no_network, flag):
    from consoleagent.webrtc import WebRtcHub
    async def noop(*args):
        pass
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__gather', noop)
    monkeypatch.setattr(RTCPeerConnection, '_RTCPeerConnection__connect', noop)
    async def run():
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        hub = WebRtcHub(ice_servers=[], audio=False)
        link = SimpleNamespace(running=True, video_fps=30, video_frame=lambda: None,
                               sender_perf_counter_enabled=flag)
        try:
            peer.addTransceiver('video', direction='recvonly')
            offer = await peer.createOffer()
            await hub.answer('offline', 'offline', dict(type=offer.type, sdp=offer.sdp), link)
            sender = next(t.sender for t in hub.peers['offline']['pc'].getTransceivers() if t.kind == 'video')
            assert hasattr(sender, '_f12_rtt_clock') is flag
            assert (sender._run_rtp.__func__ is not aiortc.RTCRtpSender._run_rtp) is flag
        finally:
            await hub.confirm_closed('offline')
            await peer.close()
    asyncio.run(run())


@pytest.mark.parametrize('version,flag', [('1.17.1', True), ('1.16.0', True), ('1.17.0', False), ('1.17.0', 'true')])
def test_fail_closed(monkeypatch, version, flag):
    monkeypatch.setattr(aiortc, '__version__', version)
    async def run():
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        sender = pc.addTrack(VideoStreamTrack())
        before = dict(sender.__dict__)
        assert not attach_sender_clock(sender, flag)
        assert sender.__dict__ == before
        await pc.close()
    asyncio.run(run())
