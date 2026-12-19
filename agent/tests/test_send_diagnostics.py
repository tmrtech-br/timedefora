import asyncio
import json
from types import SimpleNamespace as NS
import pytest
from consoleagent.media_telemetry import VideoDiagnostics, observe_video_transport, observe_network, VideoTelemetry


def test_frame_spacing_bursts_queue_and_remb(monkeypatch, caplog):
    from consoleagent import media_telemetry as m
    now = [10.0]
    monkeypatch.setattr(m.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(m.time, 'monotonic_ns', lambda: round(now[0] * 1e9))
    d = VideoDiagnostics()
    d.received(1000)
    d.consume(('private-buffer', 1, 9.98))
    d.rtp_sent(100, timestamp=900, started=10)
    now[0] = 10.002
    d.rtp_sent(200, timestamp=900, marker=True, started=10.001)
    now[0] = 10.003
    d.remb(2_000_000)
    now[0] = 10.004
    with caplog.at_level('INFO'):
        d.remb(1_000_000)
    row = d.snapshot()
    assert row['rtp_gap_p50_ms'] == pytest.approx(2)
    assert row['queue_age_p50_ms'] == pytest.approx(20)
    assert row['rtp_frame_send_p50_ms'] == pytest.approx(2)
    assert row['rtp_burst_max_packets_5ms'] == 2
    assert row['rtp_burst_max_bytes_5ms'] == 300
    assert row['rtp_frames'][0]['packets'] == 2
    assert row['rtp_frames'][0]['bytes'] == 300
    assert [e['bps'] for e in row['remb_events']] == [2_000_000, 1_000_000]
    assert row['remb_events'][1]['at_s'] == 10.004
    assert row['remb_events'][1]['source_bps'] == 2_000_000
    assert row['window_start_s'] == 10 and row['window_end_s'] == 10.004
    assert len([r for r in caplog.records if 'video_remb_drop' in r.message]) == 1
    assert 'private-buffer' not in json.dumps(row) + caplog.text


@pytest.mark.asyncio
async def test_transport_measures_await_and_filters_audio_rtcp_rtx(monkeypatch):
    from consoleagent import media_telemetry as m
    from aiortc.rtp import RtpPacket, RtcpPsfbPacket, RTCP_PSFB_PLI
    now = [20.0]
    monkeypatch.setattr(m.time, 'monotonic', lambda: now[0])
    d = VideoDiagnostics()
    sent = []
    async def send(data):
        sent.append(data)
        now[0] += .002
    sender = NS(transport=NS(_send_rtp=send), _ssrc=1, _rtx_ssrc=2)
    observe_video_transport(sender, d)
    primary = RtpPacket(payload_type=96, marker=1, timestamp=123, ssrc=1, payload=b'ab').serialize()
    await sender.transport._send_rtp(primary)
    await sender.transport._send_rtp(RtpPacket(payload_type=96, marker=1, timestamp=123, ssrc=2, payload=b'ab').serialize())
    await sender.transport._send_rtp(RtpPacket(payload_type=96, ssrc=3, payload=b'audio').serialize())
    await sender.transport._send_rtp(bytes(RtcpPsfbPacket(fmt=RTCP_PSFB_PLI, ssrc=1, media_ssrc=1)))
    row = d.snapshot()
    assert len(sent) == 4
    assert len(row['rtp_frames']) == 1
    assert row['rtp_frame_send_p50_ms'] == pytest.approx(2)
    assert row['rtp_burst_max_packets_20ms'] == 2


def test_remb_bounded_and_cross_window_drop(monkeypatch, caplog):
    from consoleagent import media_telemetry as m
    now = [0.0]
    monkeypatch.setattr(m.time, 'monotonic', lambda: now[0])
    d = VideoDiagnostics()
    for n in range(1000):
        now[0] += .01
        d.remb(2_000_000)
    row = d.snapshot()
    assert len(row['remb_events']) == 900
    assert row['remb_events_overflow'] == 100
    with caplog.at_level('INFO'):
        d.remb(500_000)
    assert len([r for r in caplog.records if 'video_remb_drop' in r.message]) == 1


@pytest.mark.asyncio
async def test_remb_receipt_before_handler_and_disabled(monkeypatch):
    from aiortc.rtp import RtcpPsfbPacket, RTCP_PSFB_APP, pack_remb_fci
    from consoleagent import media_telemetry as m
    for enabled in (True, False):
        now = [100.0]
        monkeypatch.setattr(m.time, 'monotonic', lambda: now[0])
        metrics = VideoTelemetry()
        metrics.diagnostics = VideoDiagnostics() if enabled else None
        async def original(packet):
            now[0] = 110
        sender = NS(_ssrc=8, _handle_rtcp_packet=original)
        observe_network(sender, metrics)
        await sender._handle_rtcp_packet(RtcpPsfbPacket(fmt=RTCP_PSFB_APP, ssrc=0, media_ssrc=0, fci=pack_remb_fci(800_000, [8])))
        if enabled:
            assert metrics.diagnostics.snapshot()['remb_events'][0]['at_s'] == 100
        else:
            assert metrics.diagnostics is None


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled', [False, True])
async def test_passthrough_queue_age_without_policy_change(monkeypatch, enabled):
    from consoleagent import media_telemetry as m
    from test_h264_repasse import track, SPS, PPS, IDR
    now = [10.0]
    monkeypatch.setattr(m.time, 'monotonic', lambda: now[0])
    buffer, t = track()
    d = VideoDiagnostics() if enabled else None
    t.video_diagnostics = d
    try:
        assert buffer.push(SPS + PPS + IDR, arrival=9.95)
        packet = await t.recv()
        assert bytes(packet) == SPS + PPS + IDR
        assert t.fallback is False
        if enabled:
            row = d.snapshot()
            assert row['queue_age_p50_ms'] == pytest.approx(50)
            assert row['queue_events'] == [dict(at_s=10, age_ms=50)]
    finally:
        t.stop()


@pytest.mark.asyncio
async def test_failed_send_not_counted_and_observer_error_does_not_affect_send():
    from aiortc.rtp import RtpPacket
    d = VideoDiagnostics()
    packet = RtpPacket(payload_type=96, marker=1, timestamp=1, ssrc=1, payload=b'x').serialize()
    async def fail(data):
        raise OSError('synthetic')
    sender = NS(transport=NS(_send_rtp=fail), _ssrc=1, _rtx_ssrc=2)
    observe_video_transport(sender, d)
    with pytest.raises(OSError):
        await sender.transport._send_rtp(packet)
    assert d.snapshot()['discard_send_packet'] == 1
    assert 'rtp_frames' not in d.snapshot()
    sent = []
    async def send(data):
        sent.append(data)
    d.rtp_sent = lambda *args, **kwargs: (_ for _ in ()).throw(ValueError())
    sender.transport._send_rtp = send
    observe_video_transport(sender, d)
    await sender.transport._send_rtp(packet)
    assert sent == [packet]


@pytest.mark.asyncio
async def test_foreign_and_malformed_remb_do_not_enter_diagnostics():
    from aiortc.rtp import RtcpPsfbPacket, RTCP_PSFB_APP, pack_remb_fci
    metrics = VideoTelemetry()
    metrics.diagnostics = VideoDiagnostics()
    seen = []
    async def handler(packet):
        seen.append(packet)
    sender = NS(_ssrc=8, _handle_rtcp_packet=handler)
    observe_network(sender, metrics)
    for fci in (b'bad', pack_remb_fci(800_000, [7])):
        await sender._handle_rtcp_packet(RtcpPsfbPacket(fmt=RTCP_PSFB_APP, ssrc=0, media_ssrc=0, fci=fci))
    assert len(seen) == 2
    assert 'remb_events' not in metrics.diagnostics.snapshot()


def test_periodic_log_is_compact_and_preserves_each_remb():
    from consoleagent.media_telemetry import summarize_video_diagnostics
    events = [dict(start_s=10 + n / 1000, duration_ms=n, packets=3, bytes=200, gap_max_ms=1) for n in range(100)]
    remb = [dict(at_s=10.005, bps=1_000_000), dict(at_s=10.07, bps=500_000)]
    original = dict(rtp_frames=events, queue_events=[dict(at_s=10.01, age_ms=2)], remb_events=remb)
    summary = summarize_video_diagnostics(original)
    assert len(summary['rtp_frames_100ms']) == 1
    assert summary['rtp_frames_100ms'][0]['count'] == 100
    assert summary['rtp_frames_100ms'][0]['duration_ms_max'] == 99
    assert summary['remb_events'] == remb
    assert 'rtp_frames' not in summary and 'queue_events' not in summary
    assert len(original['rtp_frames']) == 100


def test_window_keeps_peak_rtp_gap_beyond_sample_limit_and_resets(monkeypatch):
    from consoleagent import media_telemetry as m
    now = [100.0]
    monkeypatch.setattr(m.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(m.time, 'monotonic_ns', lambda: int(now[0] * 1e9))
    d = VideoDiagnostics()
    d._measure_collection = True
    d.rtp_sent(100)
    now[0] += .4
    d.rtp_sent(100)
    for _ in range(1000):
        now[0] += .001
        d.rtp_sent(100)
    row = d.snapshot()
    assert row['rtp_gap_max_ms'] == pytest.approx(400)
    assert row['rtp_gap_max_at_s'] == pytest.approx(100.4)
    assert row['rtp_gap_p95_ms'] == pytest.approx(1)
    row = d.snapshot()
    assert row['rtp_gap_max_ms'] is None


def test_periodic_and_loop_measurements_are_bounded_and_opt_in():
    d = VideoDiagnostics()
    d.periodic_block('video_metrics', 10, 10.1)
    d.loop_delay(11, .02)
    assert 'periodic_blocks' not in d.snapshot()
    d._measure_collection = True
    for i in range(40):
        d.periodic_block('video_metrics', i, i + .01)
    d.periodic_block('private', 0, 1)
    d.loop_delay(12, .02)
    d.loop_delay(13, .03)
    d.loop_delay(14, .01)
    row = d.snapshot()
    assert len(row['periodic_blocks']) == 32
    assert row['periodic_blocks'][0] == {'name': 'video_metrics', 'start_s': 0, 'end_s': .01, 'duration_ms': 10}
    assert row['loop_delay_max_ms'] == 30 and row['loop_delay_max_at_s'] == 13
    row = d.snapshot()
    assert row['loop_delay_max_ms'] is None and row['periodic_blocks'] == []


def test_window_reports_source_key_and_nonkey_mean_sizes():
    d = VideoDiagnostics()
    d.received(1000)
    d.source_keyframe(1000)
    d.received(100)
    d.received(300)
    row = d.snapshot()
    assert row['source_keyframe_mean_bytes'] == 1000
    assert row['source_p_mean_bytes'] == 200


def test_idr_arrival_and_rtp_gap_type_correlate_without_payload_retention(monkeypatch):
    from consoleagent import media_telemetry as m
    from test_h264_repasse import track, SPS, PPS, IDR
    now = [100.0]
    monkeypatch.setattr(m.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(m.time, 'monotonic_ns', lambda: int(now[0] * 1e9))
    buffer, t = track()
    d = VideoDiagnostics()
    d._measure_collection = True
    t.video_diagnostics = d
    assert buffer.push(SPS + PPS + IDR)
    d.set_rtp_au_type(m.h264_au_type([b'\x7c\x85\x11']))
    d.rtp_sent(100)
    now[0] += .2
    d.rtp_sent(100)
    now[0] += 9.8
    assert buffer.push(SPS + PPS + IDR)
    row = d.snapshot()
    assert row['rtp_gap_max_ms'] == pytest.approx(200)
    assert row['rtp_gap_max_au_type'] == 'I'
    assert row['source_idrs'] == [dict(at_s=100.0, size_bytes=len(SPS + PPS + IDR), interval_ms=None),
                                  dict(at_s=110.0, size_bytes=len(SPS + PPS + IDR), interval_ms=10000)]
    assert m.h264_au_type([b'\x41\x11']) == 'P'
    assert m.h264_au_type([b'\x78\x00\x02\x65\x01']) == 'I'
    assert m.h264_au_type([b'\x67\x01']) is None
    assert IDR.hex() not in str(row)


def test_loop_lag_probe_reuses_scheduler_and_cancels():
    from consoleagent.media_telemetry import LoopLagProbe
    from types import SimpleNamespace
    handles = []
    class Handle:
        cancelled = False
        def cancel(self): self.cancelled = True
    class Loop:
        def time(self): return 10.0
        def call_at(self, when, callback, expected):
            handle = Handle()
            handles.append((when, callback, expected, handle))
            return handle
    seen = []
    probe = LoopLagProbe(Loop(), seen.append).start()
    assert len(handles) == 1 and handles[0][0] == pytest.approx(10.1)
    handles[0][1](handles[0][2])
    assert seen == [pytest.approx(10.1)] and len(handles) == 2
    probe.cancel()
    assert handles[1][3].cancelled
    handles[1][1](handles[1][2])
    assert len(handles) == 2


def test_loop_stalls_records_timestamps_and_overflow():
    d = VideoDiagnostics()
    d._measure_collection = True
    for i in range(260): d.loop_delay(i, .06)
    d.loop_delay(300, .01)
    row = d.snapshot()
    assert row['loop_stalls_gt50ms_n'] == 260
    assert row['loop_stalls_gt50ms'][0] == {'at_s': 0, 'delay_ms': 60}
    assert len(row['loop_stalls_gt50ms']) == 256 and row['loop_stalls_overflow'] == 4


@pytest.mark.asyncio
async def test_hub_close_cancels_standalone_shared_loop_probe():
    import asyncio
    from types import SimpleNamespace
    from consoleagent.media_telemetry import LoopLagProbe
    from consoleagent.webrtc import WebRtcHub
    calls = []
    probe = LoopLagProbe(asyncio.get_running_loop(), calls.append).start()
    async def close(): pass
    hub = WebRtcHub()
    entry = {'session_id': 's1', 'pc': SimpleNamespace(close=close), 'video': None, 'audio': None,
             'loop_delay_probe': probe}
    hub.peers['c1'] = entry
    await hub.close('c1')
    await entry['closing_task']
    await asyncio.sleep(.15)
    assert probe.closed and calls == []
