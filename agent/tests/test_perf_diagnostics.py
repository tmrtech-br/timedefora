"""Offline regression tests; no physical console, production config or network."""
import asyncio
from collections import deque
import csv
import json
import logging
import re
import threading
import time
from types import SimpleNamespace

import pytest

from consoleagent.config import AgentConfig, ConfigError, load
from consoleagent.perf_diagnostics import (
    FIELDS, Histogram, PerformanceDiagnostics, TimedQueue, start_performance,
)


def config_file(tmp_path, **extra):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(dict(api_url='https://example.invalid', agent_token='test-secret',
                                   api_to_agent_token='another-secret', **extra)), encoding='utf-8')
    return path


def finish(perf):
    perf.close()
    if perf._thread:
        perf._thread.join(4)
        assert not perf._thread.is_alive()


def test_disabled_no_calls_threads_files(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('disabled diagnostics performed work')
    monkeypatch.setattr(PerformanceDiagnostics, '__init__', forbidden)
    monkeypatch.setattr(threading.Thread, 'start', forbidden)
    assert start_performance(False, tmp_path, 'ps4', None) is None
    assert list(tmp_path.iterdir()) == []
    cfg = AgentConfig('url', 'secret', 'secret')
    assert cfg.performance_diagnostics_enabled is False
    assert cfg.performance_diagnostics_dir is None


@pytest.mark.parametrize('value', [1, 'true', None, [], {}])
def test_config_enabled_strict_boolean(tmp_path, value):
    with pytest.raises(ConfigError, match='performance_diagnostics_enabled'):
        load(config_file(tmp_path, performance_diagnostics_enabled=value))


@pytest.mark.parametrize('value', [1, True, [], '', '  ', 'bad\0path'])
def test_config_directory_validation(tmp_path, value):
    with pytest.raises(ConfigError, match='performance_diagnostics_dir'):
        load(config_file(tmp_path, performance_diagnostics_dir=value))


def test_config_directory_next_to_actual_config(tmp_path):
    assert load(config_file(tmp_path)).performance_diagnostics_dir is None
    cfg = load(config_file(tmp_path, performance_diagnostics_enabled=True))
    assert cfg.performance_diagnostics_dir == str(tmp_path / 'diagnostics')
    assert load(config_file(tmp_path, performance_diagnostics_dir='custom')).performance_diagnostics_dir == 'custom'


@pytest.mark.parametrize('platform', ['ps4', 'ps5'])
def test_session_csv_log_privacy(tmp_path, caplog, platform, monkeypatch):
    caplog.set_level(logging.INFO, logger='consoleagent.perf_diagnostics')
    secret = 'token=private-secret PSN_TEST_123 console_raw_456 192.168.10.21 2001:db8::12'
    actual_enumerate = threading.enumerate
    monkeypatch.setattr(threading, 'enumerate', lambda: [
        SimpleNamespace(native_id=t.native_id, name=secret) for t in actual_enumerate()])
    receiver = SimpleNamespace(_session=SimpleNamespace(stream=None), console_id=secret, token=secret)
    loop = asyncio.new_event_loop()
    perf = start_performance(True, tmp_path, platform, loop, receiver, summary_enabled=True,
                             flags={'token': secret, 'native_ctr': True})
    assert perf is not None
    perf.measure('decrypt', .001)
    perf.control_received(time.monotonic(), 3, 100)
    perf.control_sent(time.monotonic() - .01)
    perf.enqueue()
    finish(perf)
    loop.close()
    files = list(tmp_path.glob('*.csv'))
    assert files
    rows = list(csv.DictReader(files[0].open(encoding='utf-8', newline='')))
    assert rows and tuple(rows[0]) == FIELDS
    assert rows[0]['schema_version'] == '1'
    assert rows[0]['plataforma'] == platform
    assert re.fullmatch('[a-f0-9]{32}', rows[0]['sessao_opaca'])
    assert rows[0]['cpu_proc_pct_da_maquina'] != ''
    text = files[0].read_text(encoding='utf-8') + caplog.text
    for needle in ('private-secret', 'PSN_TEST_123', 'console_raw_456', '192.168.10.21', '2001:db8::12'):
        assert needle not in text
    assert not re.search(r'\b(?:\d{1,3}\.){3}\d{1,3}\b|Bearer\s+\S+|token=', text)
    assert 'perf_summary ' in caplog.text


def test_bounded_writer_queue_counts_drop(tmp_path):
    perf = PerformanceDiagnostics(tmp_path, 'ps4', queue_size=1, summary_enabled=True)
    perf.enqueue()
    perf.enqueue()
    assert perf.pending.qsize() == 1
    assert perf._totals['descartados_n'] == 1


def test_disk_failure_does_not_escape(tmp_path, monkeypatch):
    def fail(*args):
        raise OSError('synthetic disk full')
    monkeypatch.setattr(PerformanceDiagnostics, '_write_row', fail)
    loop = asyncio.new_event_loop()
    perf = start_performance(True, tmp_path, 'ps5', loop, summary_enabled=True)
    finish(perf)
    loop.close()
    assert perf._totals['erros_escritor_n'] >= 1


def test_histogram_fixed_buckets_and_all_samples():
    hist = Histogram()
    for _ in range(10000):
        hist.add(.001)
    hist.add(.4)
    row = hist.export('lag')
    assert row['lag_n'] == 10001
    assert row['lag_p99_ms'] == 1
    assert row['lag_max_ms'] == 400
    assert sum(json.loads(row['lag_hist_ms_json']).values()) == 10001


def test_event_loop_stall_and_unavailable_executor(tmp_path):
    async def run():
        perf = start_performance(True, tmp_path, 'ps4', asyncio.get_running_loop())
        await asyncio.sleep(.03)
        time.sleep(.18)  # intentional isolated loop stall
        await asyncio.sleep(.02)
        row = perf._window_snapshot()
        assert row['loop_lag_max_ms'] > 50
        assert row['loop_stalls_gt50ms_n'] >= 1
        assert row['executor_indisponivel_n'] >= 1
        assert row.get('executor_queue_n') is None
        finish(perf)
    asyncio.run(run())


def test_executor_wait_is_measured(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    async def run():
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        release = threading.Event()
        entered = threading.Event()
        def block():
            entered.set()
            release.wait(3)
        blocker = loop.run_in_executor(None, block)
        assert entered.wait(2)
        perf = start_performance(True, tmp_path, 'ps5', loop, summary_enabled=True)
        try:
            deadline = loop.time() + 2
            while perf._probe is None and loop.time() < deadline:
                await asyncio.sleep(.01)
            assert perf._probe is not None and not perf._probe.done()
            await asyncio.sleep(.08)
        finally:
            release.set()
        await blocker
        await asyncio.wait_for(perf._probe, 2)
        row = perf._window_snapshot()
        assert row['executor_wait_n'] >= 1
        assert row['executor_wait_max_ms'] > 50
        finish(perf)
    asyncio.run(run())


def test_receiver_adapter_depth_age_overflow_and_restore(tmp_path, monkeypatch):
    from consoleagent import perf_diagnostics
    monkeypatch.setattr(perf_diagnostics.time, 'monotonic', time.perf_counter)
    perf = PerformanceDiagnostics(tmp_path, 'ps4')
    queue = deque(maxlen=2)
    adapted = TimedQueue(queue, perf)
    adapted.append(object())
    time.sleep(.002)
    assert adapted.age() > 0
    adapted.append(object())
    assert len(adapted) == 2
    adapted.clear()
    row = perf._window_snapshot()
    assert row['receiver_queue_max_n'] == 2
    assert row['receiver_queue_p95_n'] == 2
    assert row['receiver_overflow_n'] == 0  # clear alone is not a handler overflow
    assert adapted.full_clears == 1
    assert len(queue) == 0


def test_handler_hooks_measure_and_restore_without_library_edit(tmp_path):
    perf = PerformanceDiagnostics(tmp_path, 'ps5')
    decrypt = lambda data, pos: data
    fec = lambda *args: [b'data']
    cipher = SimpleNamespace(decrypt=decrypt)
    stream = SimpleNamespace(_diagnostics=None, _fec_decode=fec, fec_counters=dict(attempts=3))
    original = deque(maxlen=5000)
    handler = SimpleNamespace(_queue=original, _cipher=cipher, _v_stream=stream)
    perf._receiver = SimpleNamespace(_session=SimpleNamespace(stream=SimpleNamespace(_av_handler=handler)))
    perf._attach_receiver()
    assert cipher.decrypt(b'data', 0) == b'data'
    assert stream._fec_decode() == [b'data']
    row = perf._window_snapshot()
    assert row['decrypt_n'] == 1 and row['fec_n'] == 1
    perf.close()
    assert cipher.decrypt is decrypt and stream._fec_decode is fec
    assert handler._queue is original and stream._diagnostics is None


def test_rotation_retention_and_no_unrelated_deletion(tmp_path):
    perf = PerformanceDiagnostics(tmp_path, 'ps5', max_files=2, max_bytes=9000)
    unrelated = tmp_path / 'notes.csv'
    unrelated.write_text('keep', encoding='utf-8')
    perf._file, perf._part = None, 0
    row = dict(schema_version=1, sessao_opaca=perf.session, plataforma='ps5',
               video_diagnostics_json='x' * 3000)
    for _ in range(8):
        perf._write_row(row)
    perf._close_file()
    files = list(tmp_path.glob('perf-*.csv'))
    assert 1 <= len(files) <= 2
    assert all(p.stat().st_size <= 9000 for p in files)
    assert unrelated.read_text(encoding='utf-8') == 'keep'


def test_control_records_internal_time_without_payload(tmp_path):
    from remoteplay.media.webrtc_control import ControlChannel
    perf = PerformanceDiagnostics(tmp_path, 'ps4')
    sent = []
    control = ControlChannel(sent.append, performance=perf)
    assert control.submit('{"type":"button","name":"cross","pressed":true}')
    command = control.queue.get_nowait()
    control._apply_batch([command])
    assert sent == [{'type': 'button', 'name': 'cross', 'pressed': True}]
    row = perf._window_snapshot()
    assert row['control_callback_n'] == 1
    assert row['control_internal_n'] == 0
    assert row['control_interval_n'] == 0
    assert 'cross' not in json.dumps(row)

def test_control_callback_is_not_console_send(tmp_path):
    from remoteplay.media.webrtc_control import ControlChannel
    perf = PerformanceDiagnostics(tmp_path, 'ps4')
    control = ControlChannel(lambda command: None, performance=perf)
    control.submit('{"type":"axis","name":"left_x","value":0.5}')
    control._apply_batch([control.queue.get_nowait()])
    assert perf._window_snapshot()['control_internal_n'] == 0


def test_real_controller_async_state_and_event_send(tmp_path, monkeypatch):
    from consoleagent import perf_diagnostics
    monkeypatch.setattr(perf_diagnostics.time, 'monotonic', time.perf_counter)
    from pyremoteplay.controller import Controller
    from remoteplay.media.webrtc_control import ControlChannel
    from consoleagent.links import DirectPad
    perf = PerformanceDiagnostics(tmp_path, 'ps5')
    wire = []
    stream = SimpleNamespace(control_trace=None)
    stream._send_feedback = lambda *args, **kwargs: wire.append(1)
    stream.send_feedback = lambda *args, **kwargs: stream._send_feedback(*args, **kwargs)
    session = SimpleNamespace(stream=stream, is_stopped=False, is_ready=True)
    controller = Controller(session)
    pad = DirectPad(controller)
    perf.attach_controller(controller)
    control = ControlChannel(pad.apply, performance=perf)
    control.submit('{"type":"axis","name":"left_x","value":0.5}')
    control._apply_batch([control.queue.get_nowait()])
    assert perf._window_snapshot()['control_internal_n'] == 0
    time.sleep(.02)
    controller.update_sticks()
    row = perf._window_snapshot()
    assert row['control_internal_n'] == 1
    assert row['control_internal_max_ms'] >= 20
    control.submit('{"type":"button","name":"cross","pressed":true}')
    control._apply_batch([control.queue.get_nowait()])
    assert perf._window_snapshot()['control_internal_n'] == 1
    perf.close()
    controller.disconnect()

def test_executor_qsize_unavailable_is_counted(tmp_path):
    class Unavailable:
        def qsize(self):
            raise NotImplementedError
    class Loop:
        _default_executor = SimpleNamespace(_work_queue=Unavailable())
        def time(self):
            return 1
        def call_at(self, *args):
            return None
    perf = PerformanceDiagnostics(tmp_path, 'ps4')
    perf._loop = Loop()
    perf._window_at, perf._probe_at = 0, 0
    perf._tick(1)
    row = perf._window_snapshot()
    assert row['executor_indisponivel_n'] == 1
    assert row.get('executor_queue_n') is None


def test_receiver_existing_stream_callback_records_source(tmp_path, monkeypatch):
    from consoleagent import perf_diagnostics
    monkeypatch.setattr(perf_diagnostics.time, 'monotonic', time.perf_counter)
    from consoleagent.links import _make_receiver
    class Base:
        def handle_video_data(self, buf):
            pass
        def decode_video_frame(self, buf):
            return None
    receiver = _make_receiver(Base)
    stream = SimpleNamespace(_diagnostics=None, _fec_decode=None, fec_counters={},
                             _callback_done=receiver.handle_video_data)
    handler = SimpleNamespace(_queue=deque(maxlen=5000), _cipher=None, _v_stream=stream)
    receiver._session = SimpleNamespace(stream=SimpleNamespace(_av_handler=handler))
    perf = PerformanceDiagnostics(tmp_path, 'ps5')
    perf._receiver = receiver
    receiver.attach_performance(perf)
    stream._callback_done(b'video')
    assert perf.snapshot()['source_bitrate_bps'] is not None
    perf.close()

def test_observer_failure_does_not_block_controls(tmp_path, monkeypatch):
    from remoteplay.media.webrtc_control import ControlChannel
    perf = PerformanceDiagnostics(tmp_path, 'ps4')
    def fail(*args):
        raise RuntimeError('collector fault')
    monkeypatch.setattr(perf, 'control_received', fail)
    monkeypatch.setattr(perf, 'control_dispatch', fail)
    monkeypatch.setattr(perf, 'control_dispatched', fail)
    sent = []
    control = ControlChannel(sent.append, performance=perf)
    assert control.submit('{"type":"button","name":"cross","pressed":true}')
    control._apply_batch([control.queue.get_nowait()])
    assert len(sent) == 1
    assert perf._totals['erros_coletor_n'] >= 1

def test_observed_encoder_thread_cpu_and_disabled_no_thread_clock(tmp_path, monkeypatch):
    from consoleagent.media_telemetry import ObservedEncoder, VideoTelemetry
    encoder = SimpleNamespace(encode=lambda frame, key: ([b'encoded'], 1),
                              codec=SimpleNamespace(name='libx264', thread_count=3))
    frame = SimpleNamespace(width=64, height=64)
    metric = VideoTelemetry()
    def forbidden():
        raise AssertionError('disabled path called thread_time')
    original_clock = time.thread_time
    monkeypatch.setattr(time, 'thread_time', forbidden)
    assert ObservedEncoder(encoder, metric).encode(frame) == ([b'encoded'], 1)
    monkeypatch.setattr(time, 'thread_time', original_clock)
    metric.performance = PerformanceDiagnostics(tmp_path, 'ps4')
    ObservedEncoder(encoder, metric).encode(frame)
    row = metric.performance._window_snapshot()
    assert row['encode_thread_cpu_n'] == row['encode_wall_n'] == 1
    assert metric.performance._encoder_threads == 3


def test_network_stats_use_only_numeric_counters(tmp_path, monkeypatch):
    from consoleagent import perf_diagnostics
    monkeypatch.setattr(perf_diagnostics.time, 'monotonic', time.perf_counter)
    async def run():
        perf = PerformanceDiagnostics(tmp_path, 'ps5')
        transport = SimpleNamespace(type='transport', bytesReceived=100, bytesSent=200,
                                    ip='10.20.30.40', token='Bearer private')
        audio = SimpleNamespace(type='outbound-rtp', kind='audio', bytesSent=40)
        async def transport_stats():
            return {'private-transport-id': transport}
        async def audio_stats():
            return {'private-audio-id': audio}
        perf._sender = SimpleNamespace(transport=SimpleNamespace(getStats=transport_stats))
        perf.audio_sender = SimpleNamespace(getStats=audio_stats)
        await perf.network_sample()
        transport.bytesReceived += 100
        transport.bytesSent += 200
        audio.bytesSent += 40
        await perf.network_sample()
        row = perf._window_snapshot()
        assert row['rede_webrtc_rx_bytes_s'] > 0
        assert row['rede_webrtc_tx_bytes_s'] > 0
        assert row['audio_bitrate_bps'] > 0
        assert 'private' not in json.dumps(row) and '10.20.30.40' not in json.dumps(row)
    asyncio.run(run())


def test_active_writer_not_deleted_by_other_session(tmp_path):
    a = PerformanceDiagnostics(tmp_path, 'ps4', max_files=1)
    b = PerformanceDiagnostics(tmp_path, 'ps5', max_files=1)
    for perf in (a, b):
        perf._file, perf._part = None, 0
    a._write_row({'schema_version': 1})
    b._write_row({'schema_version': 1})
    assert a._path.exists() and b._file is None
    assert b._totals['descartados_n'] == 1
    a._close_file()
    b._write_row({'schema_version': 1})
    assert b._file is not None
    b._close_file()

@pytest.mark.asyncio
@pytest.mark.parametrize('platform', ['ps4', 'ps5'])
@pytest.mark.parametrize('enabled', [False, True])
async def test_hub_session_lifetime_and_disabled_no_collector(tmp_path, monkeypatch, platform, enabled):
    import aiortc
    from unittest.mock import AsyncMock
    from consoleagent import webrtc
    sdp = ('v=0\r\no=- 0 0 IN IP4 0.0.0.0\r\ns=-\r\nt=0 0\r\n'
           'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 VP8/90000\r\n')
    peer = SimpleNamespace(on=lambda *_: lambda f: f, addTrack=lambda _: SimpleNamespace(transport=SimpleNamespace()),
        setRemoteDescription=AsyncMock(), createAnswer=AsyncMock(return_value=SimpleNamespace(sdp=sdp, type='answer')),
        close=AsyncMock())
    async def local(answer):
        peer.localDescription = answer
    peer.setLocalDescription = local
    monkeypatch.setattr(aiortc, 'RTCPeerConnection', lambda _: peer)
    seen = []
    monkeypatch.setattr(webrtc, 'observe_sender', lambda sender, metrics, factory: seen.append(metrics) or False)
    if not enabled:
        def forbidden(*args, **kwargs):
            pytest.fail('disabled hub created a collector')
        monkeypatch.setattr(PerformanceDiagnostics, 'start', forbidden)
    receiver = SimpleNamespace(_session=SimpleNamespace(type=platform.upper(), stream=None))
    link = SimpleNamespace(running=True, video_fps=30, video_frame=lambda: None, receiver=receiver)
    hub = webrtc.WebRtcHub(audio=False, performance_diagnostics_enabled=enabled,
                          performance_diagnostics_dir=tmp_path, perf_summary_enabled=True)
    await hub.answer('not-exported-console', 'not-exported-session', dict(sdp=sdp, type='offer'), link)
    entry = hub.peers['not-exported-console']
    perf = entry.get('performance')
    assert bool(perf) is enabled
    assert 'video_diagnostics_task' not in entry
    if enabled:
        assert seen[0].diagnostics is perf and perf.plataforma == platform
    await hub.close('not-exported-console')
    await entry['closing_task']
    if enabled:
        await asyncio.to_thread(perf._thread.join, 4)
        assert perf._closed.is_set() and not perf._thread.is_alive()
        assert list(tmp_path.glob('perf-*.csv'))
    else:
        assert list(tmp_path.iterdir()) == []


def test_process_cpu_denominators_and_fec_window_delta(tmp_path):
    perf = PerformanceDiagnostics(tmp_path, 'ps4')
    stream = SimpleNamespace(fec_counters={'attempts': 7, 'recovered': 5, 'failed': 2, 'insufficient_parity': 1})
    perf._receiver = SimpleNamespace(_session=SimpleNamespace(stream=SimpleNamespace(_av_handler=SimpleNamespace(_v_stream=stream))))
    perf._last_fec = {'attempts': 3, 'recovered': 2, 'failed': 1, 'insufficient_parity': 1}
    process = SimpleNamespace(cpu_times=lambda: SimpleNamespace(user=4, system=2),
        threads=lambda: [SimpleNamespace(id=1, user_time=2, system_time=1)], num_threads=lambda: 1)
    psutil = SimpleNamespace(cpu_count=lambda: 8, cpu_percent=lambda: 25,
                            net_io_counters=lambda: SimpleNamespace(bytes_recv=200, bytes_sent=300))
    perf.count('remoteplay_av_rx_bytes', 100)
    perf.count('remoteplay_tx_bytes', 40)
    row, _ = perf._sample(process, psutil, (10, 5, {1: 2}, SimpleNamespace(bytes_recv=100, bytes_sent=100)), 12)
    assert row['cpu_proc_time_s'] == 1
    assert row['cpu_proc_pct_de_1_nucleo_logico'] == 50
    assert row['cpu_proc_pct_da_maquina'] == 6.25
    assert row['rede_agente_rx_bytes_s'] == 50
    assert row['rede_agente_tx_bytes_s'] == 20
    assert row['fec_attempts_n'] == 4 and row['fec_recovered_n'] == 3
    assert row['fec_failed_n'] == 1 and row['fec_insufficient_parity_n'] == 0
    assert json.loads(row['threads_cpu_s_json'])[0]['cpu_time_s'] == 1

def test_full_queue_cleanup_is_not_overflow(tmp_path):
    perf = PerformanceDiagnostics(tmp_path, 'ps4')
    queue = TimedQueue(deque(maxlen=2), perf)
    queue.append(object())
    queue.append(object())
    queue.clear()  # normal session teardown, not AVHandler.add_packet overflow
    assert perf._window_snapshot()['receiver_overflow_n'] == 0


def test_real_handler_overflow_counted_once_and_preserves_stop(tmp_path, monkeypatch):
    from pyremoteplay.av import AVHandler, Packet
    stopped = []
    session = SimpleNamespace(type='PS4', stream=None, stop=lambda: stopped.append(True))
    handler = AVHandler(session)
    handler._queue = deque([object(), object()], maxlen=2)
    session.stream = SimpleNamespace(_av_handler=handler)
    receiver = SimpleNamespace(_session=session)
    perf = PerformanceDiagnostics(tmp_path, 'ps4')
    perf._receiver = receiver
    monkeypatch.setattr(Packet, 'parse', lambda *args: SimpleNamespace(unit_index=0))
    perf._attach_receiver()
    handler.add_packet(b'packet')
    assert stopped == [True]
    assert handler._waiting and len(handler._queue) == 0
    assert perf._window_snapshot()['receiver_overflow_n'] == 1
    perf.close()


def test_perf_probe_records_video_window_and_cleanup(tmp_path):
    async def run():
        loop = asyncio.get_running_loop()
        perf = start_performance(True, tmp_path, 'ps5', loop, summary_enabled=True, flags={'video_diagnostics': True})
        probe = perf._handle
        assert probe is not None and not probe.closed
        perf._tick(loop.time() - .08)
        row = perf.snapshot()
        assert row['loop_delay_max_ms'] >= 80
        assert row['loop_stalls_gt50ms_n'] == 1
        assert len(row['loop_stalls_gt50ms']) == 1
        finish(perf)
        assert probe.closed
        row = perf.snapshot()
        names = {block['name'] for block in row['periodic_blocks']}
        assert {'video_diagnostics', 'perf_summary'} <= names
    asyncio.run(run())


def test_perf_summary_config_defaults_and_validation(tmp_path):
    cfg = load(config_file(tmp_path))
    assert cfg.perf_summary_enabled is False and cfg.perf_summary_interval_s == 10
    cfg = load(config_file(tmp_path, perf_summary_enabled=True, perf_summary_interval_s=60))
    assert cfg.perf_summary_enabled is True and cfg.perf_summary_interval_s == 60
    for value in (None, 1, 'true'):
        with pytest.raises(ConfigError, match='perf_summary_enabled'):
            load(config_file(tmp_path, perf_summary_enabled=value))
    for value in (True, None, '10', 0, 3601, float('nan')):
        with pytest.raises(ConfigError, match='perf_summary_interval_s'):
            load(config_file(tmp_path, perf_summary_interval_s=value))


def test_disabled_summary_never_starts_writer_or_collects_on_close(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs): pytest.fail('coleta periódica foi iniciada')
    monkeypatch.setattr(PerformanceDiagnostics, '_writer', forbidden)
    loop = asyncio.new_event_loop()
    try:
        perf = PerformanceDiagnostics(tmp_path, 'ps5')
        assert perf.summary_enabled is False
        perf.start(loop)
        perf.enqueue()
        perf.close()
        assert perf._thread is None and perf.pending.empty()
        assert list(tmp_path.iterdir()) == []
    finally:
        loop.close()


def test_summary_interval_controls_scheduling(tmp_path, monkeypatch):
    class Loop:
        now = 0.0
        _default_executor = None
        def time(self): return self.now
    perf = PerformanceDiagnostics(tmp_path, 'ps5', summary_interval_s=60, summary_enabled=True)
    perf._loop = loop = Loop()
    perf._window_at, perf._probe_at = 0, 0
    calls = []
    monkeypatch.setattr(perf, 'enqueue', lambda: calls.append(loop.now))
    loop.now = 10
    perf._tick(10)
    assert calls == []
    loop.now = 60
    perf._tick(60)
    assert calls == [60]


def test_perf_collection_marks_rtp_gap_and_preserves_measurement_opt_in(monkeypatch):
    from consoleagent import media_telemetry as m
    clock = [10.0]
    monkeypatch.setattr(m.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(m.time, 'monotonic_ns', lambda: int(clock[0] * 1e9))
    d = m.VideoDiagnostics()
    d.begin_perf_collection()
    d.rtp_sent(100)
    assert d.finish_perf_collection() is None
    d._measure_collection = True
    d.begin_perf_collection()
    clock[0] += .125
    d.rtp_sent(100)
    clock[0] += .01
    d.rtp_sent(100)
    gap = d.finish_perf_collection()
    assert gap['gap_ms'] == pytest.approx(125) and gap['at_s'] == pytest.approx(10.125)
    clock[0] += .4
    d.rtp_sent(100)
    assert d.finish_perf_collection() == gap


@pytest.mark.asyncio
async def test_slow_summary_wait_does_not_block_loop(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    def slow_sample(self, process, psutil, previous, now):
        entered.set()
        if not release.wait(3): raise RuntimeError('timeout synthetic collector')
        return {}, previous
    monkeypatch.setattr(PerformanceDiagnostics, '_sample', slow_sample)
    monkeypatch.setattr(PerformanceDiagnostics, '_write_row', lambda *args: None)
    perf = start_performance(True, tmp_path, 'ps5', asyncio.get_running_loop(), summary_enabled=True)
    try:
        perf.enqueue()
        deadline = asyncio.get_running_loop().time() + 3
        while not entered.is_set() and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(.01)
        assert entered.is_set()
        before = asyncio.get_running_loop().time()
        await asyncio.sleep(.03)
        assert asyncio.get_running_loop().time() - before < .5
    finally:
        release.set()
        finish(perf)


def test_perf_summary_includes_previous_collection_duration(tmp_path, monkeypatch, caplog):
    written = threading.Event()
    count = [0]
    def write(self, row):
        time.sleep(.02)  # escrita sintética incluída no tempo total
        count[0] += 1
        if count[0] >= 2: written.set()
    monkeypatch.setattr(PerformanceDiagnostics, '_write_row', write)
    loop = asyncio.new_event_loop()
    caplog.set_level(logging.INFO, logger='consoleagent.perf_diagnostics')
    perf = start_performance(True, tmp_path, 'ps5', loop, summary_enabled=True, flags={'video_diagnostics': True})
    try:
        perf.enqueue()
        perf.enqueue()
        assert written.wait(5)
    finally:
        finish(perf)
        loop.close()
    rows = [json.loads(record.message.split('perf_summary ', 1)[1]) for record in caplog.records
            if record.message.startswith('perf_summary ')]
    assert len(rows) >= 2 and rows[0]['perf_summary_coleta_anterior'] is None
    timing = rows[1]['perf_summary_coleta_anterior']
    assert timing['inicio_s'] <= timing['fim_s']
    assert timing['duracao_ms'] >= 20
    assert timing['rtp_gap_durante'] is None


@pytest.mark.asyncio
@pytest.mark.parametrize('explicit_off', [False, True])
async def test_hub_summary_off_keeps_video_diagnostics_and_cleans_up(tmp_path, monkeypatch, explicit_off):
    import aiortc
    from unittest.mock import AsyncMock
    from consoleagent import webrtc
    sdp = ('v=0\r\no=- 0 0 IN IP4 0.0.0.0\r\ns=-\r\nt=0 0\r\n'
           'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 VP8/90000\r\n')
    peer = SimpleNamespace(on=lambda *_: lambda f: f, addTrack=lambda _: SimpleNamespace(transport=SimpleNamespace()),
                           setRemoteDescription=AsyncMock(), createAnswer=AsyncMock(return_value=SimpleNamespace(sdp=sdp, type='answer')),
                           close=AsyncMock())
    async def local(answer): peer.localDescription = answer
    peer.setLocalDescription = local
    monkeypatch.setattr(aiortc, 'RTCPeerConnection', lambda _: peer)
    monkeypatch.setattr(webrtc, 'observe_sender', lambda *args: False)
    receiver = SimpleNamespace(_session=SimpleNamespace(type='PS5', stream=None))
    link = SimpleNamespace(running=True, video_fps=30, video_frame=lambda: None, receiver=receiver)
    options = {'perf_summary_enabled': False} if explicit_off else {}
    hub = webrtc.WebRtcHub(audio=False, performance_diagnostics_enabled=True, performance_diagnostics_dir=tmp_path,
                          video_diagnostics_enabled=True, **options)
    await hub.answer('c1', 's1', {'sdp': sdp, 'type': 'offer'}, link)
    entry = hub.peers['c1']
    perf, task = entry['performance'], entry['video_diagnostics_task']
    assert perf._thread is None and not task.done()
    await hub.close('c1')
    await entry['closing_task']
    await asyncio.sleep(0)
    assert perf._closed.is_set() and task.cancelled()
    assert list(tmp_path.iterdir()) == []
