from types import SimpleNamespace as NS
import asyncio

from consoleagent import media_telemetry as mt


def test_sliding_bursts_and_report_reset(monkeypatch):
    now = [0]
    monkeypatch.setattr(mt.time, 'monotonic_ns', lambda: now[0])
    d = mt.VideoDiagnostics()
    d.rtp_sent(100)
    now[0] = 4_000_000
    d.rtp_sent(200)
    now[0] = 20_000_000
    d.rtp_sent(400)
    row = d.snapshot()
    assert [row[f'rtp_burst_max_bytes_{ms}ms'] for ms in (5, 20, 100)] == [400, 600, 700]
    now[0] = 21_000_000
    d.rtp_sent(10)
    assert d.snapshot()['rtp_burst_max_bytes_100ms'] == 710
    now[0] = 121_000_000
    d.rtp_sent(1)
    assert d.snapshot()['rtp_burst_max_bytes_100ms'] == 1


def test_actual_context_creation_reasons_and_generated_keys():
    class Encoder:
        codec = None
        target_bitrate = 1000
    d = mt.VideoDiagnostics()
    e = Encoder()
    frame = NS(width=16, height=16)
    mt.observe_encoder_context(e, d, frame)
    e.codec = NS(width=16, height=16, bit_rate=1000)
    e.target_bitrate = 2000
    mt.observe_encoder_context(e, d, frame)
    e.codec = NS(width=16, height=16, bit_rate=2000)
    frame.width = 32
    mt.observe_encoder_context(e, d, frame)
    e.codec = NS(width=32, height=16, bit_rate=2000)
    d.generated_keyframe([b'\x65abc'], 'video/H264')
    d.generated_keyframe([b'\x7c\x85abc'], 'video/H264')
    d.generated_keyframe([b'\x78\x00\x02\x65a'], 'video/H264')
    d.generated_keyframe([b'\x10\x00abc'], 'video/VP8')
    d.generated_keyframe([b'\x10\x01abc'], 'video/VP8')
    row = d.snapshot()
    assert row['encoder_created_initial'] == 1
    assert row['encoder_recreated_bitrate'] == 1
    assert row['encoder_recreated_resolution'] == 1
    assert row['encoder_keyframes_generated'] == 4


def test_discards_and_raw_negative_rtt_are_independent():
    d = mt.VideoDiagnostics()
    d.produced(('source', 1))
    d.produced(('source', 2))
    d.discard('decode')
    d.discard('send')
    d.raw_rtt(-.125)
    row = d.snapshot()
    assert row['discard_relay'] == row['discard_decode'] == row['discard_send'] == 1
    assert row['rtt_invalid_negative'] == 1
    assert row['rtt_raw_last_ms'] == -125
    assert 'rtt_invalid_negative' not in d.snapshot()


def test_transport_filters_audio_rtcp_and_preserves_errors():
    sent = []
    async def send(data):
        if data.endswith(b'fail'):
            raise ValueError('synthetic')
        sent.append(data)
    transport = NS(_send_rtp=send)
    d = mt.VideoDiagnostics()
    mt.observe_video_transport(NS(transport=transport, _ssrc=7, _rtx_ssrc=8), d)
    def packet(ssrc, tail=b''):
        return b'\x80\x60' + bytes(6) + ssrc.to_bytes(4, 'big') + tail
    async def run():
        await transport._send_rtp(packet(7))
        await transport._send_rtp(packet(8))
        await transport._send_rtp(packet(9))
        await transport._send_rtp(b'\x80\xc8' + bytes(10))
        try:
            await transport._send_rtp(packet(7, b'fail'))
        except ValueError:
            pass
        else:
            assert False, 'transport exception must propagate'
    asyncio.run(run())
    row = d.snapshot()
    assert len(sent) == 4
    assert row['rtp_burst_max_bytes_100ms'] == 24
    assert row['discard_send_packet'] == 1


def test_rtcp_raw_sample_does_not_write_aiortc_rtt(monkeypatch):
    from aiortc.rtp import RtcpRrPacket, RtcpReceiverInfo
    d = mt.VideoDiagnostics()
    calls = []
    async def original(packet):
        calls.append(packet)
    sender = NS(_ssrc=7, _handle_rtcp_packet=original,
                _RTCRtpSender__lsr=3, _RTCRtpSender__lsr_time=10.,
                _RTCRtpSender__rtt=-.2)
    metrics = NS(diagnostics=d)
    mt.observe_network(sender, metrics)
    monkeypatch.setattr(mt.time, 'monotonic', lambda: 10.5)
    report = RtcpReceiverInfo(ssrc=7, fraction_lost=0, packets_lost=0,
        highest_sequence=1, jitter=0, lsr=3, dlsr=65536)
    packet = RtcpRrPacket(ssrc=9, reports=[report])
    asyncio.run(sender._handle_rtcp_packet(packet))
    assert calls == [packet]
    assert sender._RTCRtpSender__rtt == -.2
    row = d.snapshot()
    assert row['rtt_invalid_negative'] == 1
    assert row['rtt_invalid_raw_last_ms'] == -500


def test_decode_none_and_exception_count_only_with_diagnostics():
    from consoleagent.links import _make_receiver
    class Base:
        def decode_video_frame(self, buf):
            if buf == b'fail':
                raise ValueError('synthetic')
            return None
    plain = _make_receiver(Base)
    assert type(plain).decode_video_frame is Base.decode_video_frame
    d = mt.VideoDiagnostics()
    observed = _make_receiver(Base, diagnostics=d)
    assert observed.decode_video_frame(b'empty') is None
    try:
        observed.decode_video_frame(b'fail')
    except ValueError:
        pass
    else:
        assert False, 'decode exception must propagate'
    assert d.snapshot()['discard_decode'] == 2
