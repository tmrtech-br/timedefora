"""F0b: offline observability regressions, without a console or service."""
from collections import deque
import json
import logging
from types import SimpleNamespace as NS

import pytest

from consoleagent.video_quality import resolve_console_flag
from consoleagent.links import DirectPad, _make_receiver
from consoleagent.media_telemetry import VideoDiagnostics
from consoleagent.perf_diagnostics import PerformanceDiagnostics
from pyremoteplay.control_trace import ControlTrace, MAX_BYTES, RECORD


@pytest.mark.parametrize('option', ['controls_robust_enabled', 'sender_perf_counter_enabled'])
@pytest.mark.parametrize('key', ['uuid', 'transport', 'name', 'missing'])
def test_local_flags_resolve_all_keys(option, key):
    body = {'target': {'console_identifier': 'transport', 'console_name': 'name', 'console_name_unique': True}}
    cfg = NS(consoles={key: {option: True}})
    assert resolve_console_flag(cfg, 'uuid', body, option) is (key != 'missing')


@pytest.mark.parametrize('option', ['controls_robust_enabled', 'sender_perf_counter_enabled'])
def test_local_false_wins_and_missing_option_does_not_shadow(option):
    body = {'target': {'console_identifier': 'transport', 'console_name': 'name', 'console_name_unique': True}}
    cfg = NS(consoles={'uuid': {option: False}, 'transport': {option: True}, 'name': {option: True}})
    assert resolve_console_flag(cfg, 'uuid', body, option) is False
    cfg.consoles['uuid'] = {'other': True}
    assert resolve_console_flag(cfg, 'uuid', body, option) is True
    cfg.consoles['transport'][option] = False
    assert resolve_console_flag(cfg, 'uuid', body, option) is False


@pytest.mark.parametrize('unique', [None, False, 'true'])
def test_name_requires_confirmed_uniqueness(unique):
    cfg = NS(consoles={'name': {'controls_robust_enabled': True}})
    assert not resolve_console_flag(cfg, 'uuid', {'console_name': 'name', 'console_name_unique': unique}, 'controls_robust_enabled')


def test_active_cadence_excludes_keepalive_and_idle(monkeypatch):
    from consoleagent.input_timing import InputTiming
    monkeypatch.setattr(InputTiming, "REPORT_SECONDS", 1000)
    controller = NS(last_state_was_keepalive=False)
    pad = DirectPad(controller)
    for at in (0, .01, .02, 64.02, 64.03):
        pad._state_sent(at)
    assert list(pad.send_timing.samples) == pytest.approx([10, 10, 10])
    assert list(pad.idle_timing.samples) == pytest.approx([64000])
    controller.last_state_was_keepalive = True
    pad._state_sent(65)
    pad._state_sent(66)
    assert list(pad.keepalive_timing.samples) == [1000]
    assert len(pad.send_timing.samples) == 3


def test_trace_default_extended_deadline_and_memory_limit(monkeypatch):
    clock = NS(now=0)
    default = ControlTrace(clock=lambda: clock.now)
    assert default.deadline == 120_000_000_000
    extended = ControlTrace(seconds=600, clock=lambda: clock.now, max_bytes=8 * RECORD.size)
    clock.now = 599_000_000_000
    extended._record(extended.rx, 1, 1, 1, (0, 0, 0, 0), 1)
    assert extended.rx.used == RECORD.size
    clock.now = 600_000_000_000
    extended._record(extended.rx, 1, 1, 1, (0, 0, 0, 0), 1)
    assert extended.rx.used == RECORD.size
    assert len(extended.rx.buffer) + len(extended.tx.buffer) <= MAX_BYTES
    monkeypatch.setenv('CONTROL_TRACE_ENABLED', 'true')
    monkeypatch.setenv('CONTROL_TRACE_SECONDS', '600')
    assert ControlTrace.from_environment() is not None
    for invalid in ('601', '0', 'nan', 'invalid'):
        monkeypatch.setenv('CONTROL_TRACE_SECONDS', invalid)
        assert ControlTrace.from_environment() is None


@pytest.mark.parametrize('perf_on,diagnostics_on', [(False, True), (True, True), (True, False)])
def test_receiver_origin_follows_current_observer(tmp_path, monkeypatch, perf_on, diagnostics_on):
    from consoleagent import media_telemetry as mt
    clock = NS(now=100.)
    monkeypatch.setattr(mt.time, 'monotonic', lambda: clock.now)
    class Base:
        def handle_video_data(self, buf):
            self.decode_video_frame(buf)
        def decode_video_frame(self, buf):
            return NS(key_frame=buf[0] == 1)
    old = VideoDiagnostics() if diagnostics_on else None
    receiver = _make_receiver(Base, diagnostics=old)
    observer = old
    if perf_on:
        observer = PerformanceDiagnostics(tmp_path, 'ps5')
        stream = NS(_diagnostics=old, _fec_decode=None, fec_counters={}, _callback_done=receiver.handle_video_data)
        handler = NS(_queue=deque(maxlen=5000), _cipher=None, _v_stream=stream)
        receiver._session = NS(stream=NS(_av_handler=handler))
        observer._receiver = receiver
        receiver.attach_performance(observer)
    clock.now = 101.
    receiver.handle_video_data(b'\1' * 200)
    clock.now = 102.
    receiver.handle_video_data(b'\0' * 100)
    clock.now = 110.
    row = observer.snapshot()
    assert row['source_bitrate_bps'] == 240
    assert row['source_fps'] == .2
    assert row['source_keyframe_mean_bytes'] == 200
    assert row['source_p_mean_bytes'] == 100
    assert len(row['source_per_second']) == 2
    if perf_on:
        if old is not None:
            assert old.snapshot()['source_bitrate_bps'] is None
        observer.close()
        assert receiver.video_diagnostics is old


def test_psn_request_is_visible_without_secrets(caplog):
    from remoteplay.psn.private_logs import private_ps5_logs
    from pyremoteplay.stream_packets import get_launch_spec
    from pyremoteplay.const import Resolution, FPS, Quality, StreamType
    with caplog.at_level(logging.DEBUG), private_ps5_logs():
        for name in ('pyremoteplay.stream_packets', 'pyremoteplay.crypt', 'httpx'):
            logging.getLogger(name).error('SECRET token=Bearer-private handshakeKey=private 192.0.2.10')
        get_launch_spec(b'SECRET-HANDSHAKE!', 'PS5', Resolution.RESOLUTION_720P,
                        FPS.LOW, Quality.MEDIUM, StreamType.H264, False, 1, 1200)
    assert caplog.text.count('event=ps5.pedido') == 1
    assert 'bwKbpsSent=' in caplog.text
    for private in ('SECRET', 'handshakeKey', 'token=', 'Bearer-private', '192.0.2.10'):
        assert private not in caplog.text
    request = [r for r in caplog.records if r.name == 'consoleagent.ps5_request']
    assert len(request) == 1
    import re
    assert re.fullmatch(r'event=ps5\.pedido bwKbpsSent=\d+ width=\d+ height=\d+ maxFps=\d+ codec=(avc|hevc) mtu=\d+', request[0].getMessage())

def test_performance_window_logs_same_source_snapshot(tmp_path, monkeypatch, caplog):
    import psutil
    from consoleagent import media_telemetry as mt
    clock = NS(now=100.)
    monkeypatch.setattr(mt.time, 'monotonic', lambda: clock.now)
    observer = PerformanceDiagnostics(tmp_path, 'ps5')
    process = psutil.Process()
    cpu = process.cpu_times()
    previous = (100., cpu.user + cpu.system, {}, psutil.net_io_counters())
    clock.now = 101.
    observer.received(200)
    observer.source_keyframe(200)
    clock.now = 102.
    observer.received(100)
    clock.now = 110.
    with caplog.at_level(logging.INFO, logger='consoleagent.perf_diagnostics'):
        row, _ = observer._sample(process, psutil, previous, clock.now)
    payload = json.loads(row['video_diagnostics_json'])
    records = [r for r in caplog.records if r.getMessage().startswith('video_diagnostics ')]
    assert len(records) == 1
    logged = json.loads(records[0].getMessage().split(' ', 1)[1])
    for key in ('source_bitrate_bps', 'source_fps', 'source_keyframe_mean_bytes', 'source_p_mean_bytes', 'source_per_second'):
        assert logged[key] == payload[key]
    assert payload['source_bitrate_bps'] == 240
    assert len(payload['source_per_second']) == 2
    assert observer.snapshot()['source_bitrate_bps'] is None
    observer.close()


@pytest.mark.parametrize('flag', [False, True])
def test_controls_activation_logged_once_for_connection(monkeypatch, caplog, flag):
    import asyncio
    from consoleagent import webrtc
    def barrier(*args, **kwargs):
        raise ValueError('offline barrier')
    monkeypatch.setattr(webrtc, 'make_link_video_track', barrier)
    async def run():
        hub = webrtc.WebRtcHub(ice_servers=[])
        link = NS(controls_robust_enabled=flag)
        try:
            for _ in range(2):
                with pytest.raises(ValueError, match='offline barrier'):
                    await hub._answer('c', 's', {}, link, on_input=lambda x: None)
                await hub.confirm_closed('c')
        finally:
            await hub.confirm_closed('c')
    with caplog.at_level(logging.INFO, logger='consoleagent.webrtc'):
        asyncio.run(run())
    messages = [r.getMessage() for r in caplog.records if r.getMessage().startswith('controls_robust aplicado=')]
    assert messages == ['controls_robust aplicado=' + str(flag).lower()]

@pytest.mark.parametrize('seconds', [1, 120, 600, 0, 601, True, 1.5, '600'])
def test_local_trace_window_validation(tmp_path, seconds):
    from consoleagent.config import load, ConfigError
    path = tmp_path / 'test-config.json'
    path.write_text(json.dumps(dict(api_url='https://example.invalid', agent_token='fake',
                                   api_to_agent_token='fake', control_trace_seconds=seconds)), encoding='utf-8')
    if type(seconds) is int and 1 <= seconds <= 600:
        assert load(path).control_trace_seconds == seconds
    else:
        with pytest.raises(ConfigError, match='control_trace_seconds'):
            load(path)

@pytest.mark.parametrize('perf_on', [False, True])
@pytest.mark.parametrize('method,outcome', [
    ('received', 'frame'), ('source_keyframe', 'frame'), ('timing', 'frame'),
    ('discard', 'none'), ('discard', 'error'), ('timing', 'error'),
    ('produced', 'frame'), ('format', 'frame'),
])
def test_collector_failure_never_breaks_video(tmp_path, monkeypatch, caplog, perf_on, method, outcome):
    frame = NS(key_frame=True, width=16, height=16)
    decoded = []
    class Base:
        def handle_video_data(self, buf):
            result = self.decode_video_frame(buf)
            decoded.append(result)
            if result is not None:
                self.handle_video(result)
        def decode_video_frame(self, buf):
            if outcome == 'error':
                raise ValueError('original decoder failure')
            return None if outcome == 'none' else frame
    observer = VideoDiagnostics()
    receiver = _make_receiver(Base, diagnostics=observer)
    if perf_on:
        observer = PerformanceDiagnostics(tmp_path, 'ps5')
        stream = NS(_diagnostics=None, _fec_decode=None, fec_counters={}, _callback_done=receiver.handle_video_data)
        handler = NS(_queue=deque(maxlen=5000), _cipher=None, _v_stream=stream)
        receiver._session = NS(stream=NS(_av_handler=handler))
        observer._receiver = receiver
        receiver.attach_performance(observer)
    def broken(*args):
        raise RuntimeError('SECRET collector token=private 192.0.2.10')
    monkeypatch.setattr(observer, method, broken)
    with caplog.at_level(logging.WARNING, logger='consoleagent.links'):
        for _ in range(2):
            if outcome == 'error':
                with pytest.raises(ValueError, match='original decoder failure'):
                    receiver.handle_video_data(b'video')
            else:
                receiver.handle_video_data(b'video')
    if outcome == 'frame':
        assert decoded == [frame, frame]
        assert receiver.latest_video is frame and receiver.video_frames == 2
    elif outcome == 'none':
        assert decoded == [None, None]
    assert receiver.video_access_units == 2
    warnings = [r for r in caplog.records if r.name == 'consoleagent.links']
    assert len(warnings) == 1
    assert warnings[0].getMessage() == 'event=video.diagnostics_failed acao=continuar_video'
    assert 'SECRET' not in caplog.text and '192.0.2.10' not in caplog.text
    if perf_on:
        observer.close()

@pytest.mark.parametrize('diagnostics_on', [False, True])
def test_optional_source_size_failure_cannot_interrupt_decode(caplog, diagnostics_on):
    calls = []
    class Unsized:
        def __len__(self):
            calls.append('len')
            raise TypeError('SECRET invalid source size')
    payload = Unsized()
    delivered = []
    class Base:
        def handle_video_data(self, buf):
            delivered.append(buf)
    observer = VideoDiagnostics() if diagnostics_on else None
    receiver = _make_receiver(Base, diagnostics=observer)
    with caplog.at_level(logging.WARNING, logger='consoleagent.links'):
        receiver.handle_video_data(payload)
        receiver.handle_video_data(payload)
    assert delivered == [payload, payload]
    assert calls == (['len', 'len'] if diagnostics_on else [])
    assert len(caplog.records) == (1 if diagnostics_on else 0)
    assert 'SECRET' not in caplog.text
