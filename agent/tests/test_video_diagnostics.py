import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS
import pytest
from consoleagent.config import AgentConfig, ConfigError, load
from consoleagent.media_telemetry import VideoDiagnostics


def test_received_source_window_before_decode_and_output(monkeypatch):
    from consoleagent import media_telemetry
    from consoleagent.links import _make_receiver
    now = [100.0]
    monkeypatch.setattr(media_telemetry.time, 'monotonic', lambda: now[0])
    d = VideoDiagnostics()
    frame = NS(width=1280, height=720, key_frame=True)
    class Base:
        def handle_video_data(self, buf):
            result = self.decode_video_frame(buf)
            if result is not None:
                self.handle_video(result)
        def decode_video_frame(self, buf):
            return frame if buf else None
    receiver = _make_receiver(Base, diagnostics=d)
    receiver.handle_video_data(b'a' * 1000)
    frame.key_frame = False
    receiver.handle_video_data(b'b' * 500)
    receiver.handle_video_data(b'')  # no delivered AU or decoded frame
    now[0] += 2
    row = d.snapshot()
    assert row['source_bitrate_bps'] == 6000
    assert row['source_fps'] == 1
    assert row['source_keyframe_mean_bytes'] == 1000
    assert row['source_size'] == [1280, 720]
    assert all(v is None for v in d.snapshot().values())
    now[0] += 2
    receiver.handle_video_data(b'c' * 500)
    row = d.snapshot()
    assert row['source_bitrate_bps'] == 2000
    assert row['source_fps'] == .5
    assert row['source_keyframe_mean_bytes'] is None


@pytest.mark.asyncio
async def test_bt709_limited_yuv_reaches_libx264_without_conversion(monkeypatch):
    import av
    from consoleagent.links import _make_receiver
    from pyremoteplay.receiver import AVReceiver
    from consoleagent.webrtc import make_link_video_track
    from consoleagent.video_encoder import PresetH264
    frame = av.VideoFrame(128, 72, 'yuv420p')
    frame.colorspace = frame.color_primaries = frame.color_trc = 1
    frame.color_range = 1
    for plane in frame.planes:
        plane.update(bytes([128]) * plane.buffer_size)
    class Decoder:
        def decode(self, packet):
            return [frame]
    # Real receiver conversion decision; the synthetic decoder supplies BT.709 YUV.
    decoded = AVReceiver.video_frame(b'synthetic', Decoder(), 'yuv420p')
    assert decoded is frame
    receiver = _make_receiver(AVReceiver)
    receiver.handle_video(decoded)
    link = NS(receiver=receiver, running=True, video_fps=30,
              video_frame=lambda: receiver.latest_video)
    track = make_link_video_track(link, 128)
    try:
        forwarded, real = track._grab()
        assert real and forwarded is frame
        encoder = PresetH264(4000, 'veryfast')
        context = encoder._open(forwarded, 2_500_000)
        class Spy:
            pix_fmt = context.pix_fmt
            width, height, bit_rate = context.width, context.height, context.bit_rate
            def encode(self, incoming):
                assert incoming is frame
                assert incoming.colorspace == incoming.color_range == 1
                assert incoming.color_primaries == incoming.color_trc == 1
                return context.encode(incoming)
        encoder.codec = Spy()
        assert list(encoder._encode_frame(forwarded, True))
    finally:
        track.stop()


def test_source_bytes_survive_decode_failure(monkeypatch):
    from consoleagent import media_telemetry
    from consoleagent.links import _make_receiver
    now = [0.0]
    monkeypatch.setattr(media_telemetry.time, 'monotonic', lambda: now[0])
    d = VideoDiagnostics()
    class Base:
        def handle_video_data(self, buf):
            self.decode_video_frame(buf)
        def decode_video_frame(self, buf):
            raise ValueError('synthetic decode failure')
    receiver = _make_receiver(Base, diagnostics=d)
    with pytest.raises(ValueError, match='synthetic decode failure'):
        receiver.handle_video_data(b'not-decodable')
    now[0] = 2
    row = d.snapshot()
    assert row['source_bitrate_bps'] == len(b'not-decodable') * 4
    assert row['source_fps'] == .5
    assert row['source_keyframe_mean_bytes'] is None
    assert row['source_size'] is None


def test_default_and_strict_config(tmp_path):
    assert AgentConfig('x', 'x', 'x').video_diagnostics_enabled is False
    path = tmp_path / 'test.json'
    path.write_text(json.dumps(dict(api_url='x', agent_token='x', api_to_agent_token='x', video_diagnostics_enabled='false')))
    with pytest.raises(ConfigError, match='video_diagnostics_enabled'):
        load(path)


def test_window_bounded_percentiles_and_no_identifiers():
    d = VideoDiagnostics()
    empty = d.snapshot()
    assert all(v is None for v in empty.values())
    d.au(True)
    d.au(False)
    d.fec('attempts'); d.fec('recovered'); d.fec('failed')
    for n in range(1000):
        d.timing('decode', n / 1000)
    d.produced(('private-receiver', 1)); d.produced(('private-receiver', 2))
    d.consume(('private-receiver', 2, 0))
    d.consume(('private-receiver', 2, 0))
    d.fallback('prazo')
    d.fallback('secret-token-address-SDP')
    d.format(NS(name='h264', profile='High', level=42), NS(width=1280, height=720, colorspace=2, color_range=0, color_primaries=2, color_trc=2))
    d.encoder('libx264')
    assert len(d._times['decode']) == 900
    row = d.snapshot()
    assert row['au_complete'] == row['au_incomplete'] == 1
    assert row['fec_attempts'] == row['fec_recovered'] == row['fec_failed'] == 1
    assert (row['frames_new'], row['frames_repeated'], row['frames_discarded']) == (1, 1, 1)
    assert row['decode_p50_ms'] == 549 and row['decode_p95_ms'] == 954
    assert row['scale_p50_ms'] is None and row['encode_p95_ms'] is None
    assert row['source_color'] is None
    assert row['fallback'] == 'unavailable'
    assert 'private' not in json.dumps(row) and 'secret' not in json.dumps(row)
    assert not any(k in json.dumps(row) for k in ('stream_id', 'origem_seq', 'token', 'SDP'))
    assert all(v is None for v in d.snapshot().values())


def test_atomic_window_under_threads():
    d = VideoDiagnostics()
    def work(_):
        for i in range(1000):
            d.au(i % 2 == 0)
    with ThreadPoolExecutor(4) as pool:
        futures = [pool.submit(work, i) for i in range(4)]
        rows = [d.snapshot() for _ in range(30)]
        for future in futures: future.result()
    rows.append(d.snapshot())
    assert sum(r['au_complete'] or 0 for r in rows) == 2000
    assert sum(r['au_incomplete'] or 0 for r in rows) == 2000


@pytest.mark.parametrize('enabled', [False, True])
def test_reassembly_and_fec_paths_preserve_output(monkeypatch, enabled):
    from pyremoteplay.av import AVStream
    d = VideoDiagnostics() if enabled else None
    out = []
    stream = AVStream('video', b'', out.append, lambda *_: None, diagnostics=d)
    def unit(frame, index, fec=False):
        return NS(frame_index=frame, unit_index=index, data=b'\0\0data',
                  frame_length=3, frame_length_src=2, frame_length_fec=1,
                  is_last_src=index == 1, is_fec=fec, is_last=index == 2,
                  index=frame * 3 + index)
    stream.handle(unit(1, 1)); stream.handle(unit(1, 0))
    stream.handle(unit(1, 0))  # duplicate, no double count
    assert len(out) == 1 and out[0].endswith(b'datadata')
    fake = NS(decode=lambda *args: [b'\0\0data'] * 2)
    monkeypatch.setattr(stream, '_fec_decode', lambda *args: fake.decode(*args))
    stream.handle(unit(2, 0)); stream.handle(unit(2, 2, True))
    stream.handle(unit(4, 0))  # recovery already happened at source+parity == k
    assert len(out) == 2 and out[1].endswith(b'datadata')
    fake.decode = lambda *args: b''
    stream.handle(unit(4, 2, True)); stream.handle(unit(6, 0))
    def fail(*args): raise ValueError('synthetic')
    fake.decode = fail
    stream.handle(unit(6, 2, True)); stream.handle(unit(8, 0))
    assert len(out) == 2
    if enabled:
        row = d.snapshot()
        assert row['au_complete'] == 2 and row['au_incomplete'] == 2
        assert row['fec_attempts'] == 3 and row['fec_recovered'] == 1 and row['fec_failed'] == 2


def _visible_yuv420p_planes(frame):
    """Compare 8-bit Y/U/V pixels, excluding row padding and buffer tails."""
    assert frame.format.name == 'yuv420p'
    result = []
    for plane in frame.planes:
        data = bytes(plane)
        result.append(b''.join(
            data[row * plane.line_size:row * plane.line_size + plane.width]
            for row in range(plane.height)
        ))
    return result


@pytest.mark.parametrize('changed_plane', [0, 1, 2])
def test_visible_yuv420p_planes_ignore_padding_but_detect_pixels(changed_plane):
    import av
    first, second = (av.VideoFrame(18, 10, 'yuv420p') for _ in range(2))
    for frame, padding in ((first, 0), (second, 190)):
        for plane in frame.planes:
            assert plane.line_size > plane.width
            data = bytearray([padding]) * plane.buffer_size
            for row in range(plane.height):
                start = row * plane.line_size
                data[start:start + plane.width] = bytes([128]) * plane.width
            plane.update(data)
    assert [bytes(p) for p in first.planes] != [bytes(p) for p in second.planes]
    assert _visible_yuv420p_planes(first) == _visible_yuv420p_planes(second)
    assert [len(p) for p in _visible_yuv420p_planes(first)] == [180, 45, 45]

    plane = second.planes[changed_plane]
    data = bytearray(plane)
    data[(plane.height - 1) * plane.line_size + plane.width - 1] = 129
    plane.update(data)
    assert _visible_yuv420p_planes(first) != _visible_yuv420p_planes(second)


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled', [False, True])
async def test_pipeline_identical_and_flag_independent(monkeypatch, enabled):
    import av
    from fractions import Fraction
    from consoleagent.links import _make_receiver
    from consoleagent.webrtc import make_link_video_track
    monkeypatch.delenv('CONTROL_TRACE_ENABLED', raising=False)
    d = VideoDiagnostics() if enabled else None
    frame = av.VideoFrame(128, 72, 'yuv420p')
    for plane in frame.planes: plane.update(bytes([128]) * plane.buffer_size)
    class Base:
        video_decoder = NS(name='h264', profile='High')
        def decode_video_frame(self, buf):
            assert buf == b'synthetic'
            return frame
        def handle_video_data(self, buf):
            self.handle_video(self.decode_video_frame(buf))
    receiver = _make_receiver(Base, diagnostics=d)
    receiver.handle_video_data(b'synthetic')
    receiver.handle_video_data(b'synthetic')  # overwritten before consume
    link = NS(receiver=receiver, running=True, video_fps=30, video_frame=lambda: receiver.latest_video)
    track = make_link_video_track(link, 64, diagnostics=d)
    async def stamp(): return 99, Fraction(1, 90000)
    track.next_timestamp = stamp
    try:
        first, second = await track.recv(), await track.recv()
        assert first.width == second.width == 64 and first.height == second.height == 36
        assert first.pts == second.pts == 99
        assert _visible_yuv420p_planes(first) == _visible_yuv420p_planes(second)
        assert track.source_metrics is None  # CONTROL_TRACE remains off
        if enabled:
            row = d.snapshot()
            assert (row['frames_new'], row['frames_repeated'], row['frames_discarded']) == (1, 1, 1)
            assert row['source_codec'] == 'h264' and row['source_size'] == [128, 72]
            assert row['decode_p50_ms'] is not None and row['scale_p95_ms'] is not None
        else:
            assert receiver._video_evidence is None
            assert 'decode_video_frame' not in type(receiver).__dict__
    finally:
        track.stop()


def test_observed_encoder_and_fallback_do_not_change_calls(caplog):
    from consoleagent.media_telemetry import ObservedEncoder, VideoTelemetry
    from remoteplay.media.encoded_h264 import log_repasse
    from unittest.mock import Mock
    metrics = VideoTelemetry()
    metrics.diagnostics = d = VideoDiagnostics()
    encoder = Mock(codec=NS(name='libx264'), target_bitrate=1000)
    encoder.encode.return_value = ([b'payload'], 99)
    observed = ObservedEncoder(encoder, metrics)
    frame = NS(width=64, height=36)
    assert observed.encode(frame, True) == ([b'payload'], 99)
    encoder.encode.assert_called_once_with(frame, True)
    with caplog.at_level('INFO'):
        log_repasse(NS(video_diagnostics=d), 'prazo', 'acao=recodificar')
    row = d.snapshot()
    assert row['encode_p95_ms'] is not None and row['encoder'] == 'libx264'
    assert row['fallback'] == 'prazo'


@pytest.mark.asyncio
async def test_report_emits_empty_as_null_without_identifiers(monkeypatch, caplog):
    import asyncio
    import consoleagent.media_telemetry as m
    calls = 0
    async def sleep(seconds):
        nonlocal calls
        calls += 1
        assert seconds == 10
        if calls == 2: raise asyncio.CancelledError
    monkeypatch.setattr(m.asyncio, 'sleep', sleep)
    with caplog.at_level('INFO'), pytest.raises(asyncio.CancelledError):
        await m.report_video_diagnostics(VideoDiagnostics())
    entries = [r.getMessage() for r in caplog.records if r.getMessage().startswith('video_diagnostics ')]
    assert len(entries) == 1
    assert all(v is None for v in json.loads(entries[0].split(' ', 1)[1]).values())


def test_consume_old_frame_does_not_clear_new_pending_frame():
    d = VideoDiagnostics()
    d.produced(('r', 1)); d.produced(('r', 2))
    d.consume(('r', 1, 0))
    d.produced(('r', 3))
    assert d.snapshot()['frames_discarded'] == 2


@pytest.mark.parametrize('value', ['true', 'false', 0, 1, None, [], {}])
def test_config_rejects_non_boolean(tmp_path, value):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(dict(api_url='offline', agent_token='synthetic',
        api_to_agent_token='synthetic', video_diagnostics_enabled=value)))
    with pytest.raises(ConfigError, match='video_diagnostics_enabled'):
        load(path)


@pytest.mark.parametrize('trace', ['true', 'false'])
def test_link_option_is_independent_of_control_trace(monkeypatch, trace):
    from consoleagent.links import DirectLink, PsnLink
    monkeypatch.setenv('CONTROL_TRACE_ENABLED', trace)
    for link_class in (DirectLink, PsnLink):
        assert link_class().video_diagnostics is None
        assert isinstance(link_class(video_diagnostics_enabled=True).video_diagnostics, VideoDiagnostics)
    assert __import__('os').environ['CONTROL_TRACE_ENABLED'] == trace


def test_successful_passthrough_is_not_a_fallback():
    from remoteplay.media.encoded_h264 import log_repasse
    d = VideoDiagnostics()
    log_repasse(NS(video_diagnostics=d), 'ativo', 'primeiro_pacote_enviado=true')
    assert d.snapshot()['fallback'] is None


def test_declared_format_only_and_effective_encoder_changes():
    d = VideoDiagnostics()
    d.format(NS(name='hevc', profile='Main 10', level=120),
             NS(width=1920, height=1080, colorspace=1, color_range=1, color_primaries=1, color_trc=1))
    d.encoder('h264_nvenc')
    row = d.snapshot()
    assert (row['source_codec'], row['source_profile'], row['source_level']) == ('hevc', 'Main 10', 120)
    assert row['source_color'] == dict(colorspace=1, color_range=1, color_primaries=1, color_trc=1)
    assert row['encoder'] == 'h264_nvenc'
    d.encoder('libx264')
    assert d.snapshot()['encoder'] == 'libx264'
    d.encoder('secret-token')
    d.format(NS(name='secret-token', profile='SDP', level='address'), NS(width=64, height=36))
    assert 'secret' not in json.dumps(d.snapshot())


def test_diagnostics_are_never_attached_to_audio_stream():
    from pyremoteplay.av import AVHandler
    d = VideoDiagnostics()
    receiver = NS(video_diagnostics=d, handle_video_data=lambda _: None,
                  handle_audio_data=lambda _: None, _get_audio_codec=lambda _: None)
    handler = AVHandler(NS())
    handler._receiver = receiver
    handler.set_headers(b'', b'')
    assert handler._v_stream._diagnostics is d
    assert handler._a_stream._diagnostics is None


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled', [False, True])
async def test_hub_connects_common_window_and_cancels_reporter(monkeypatch, enabled):
    import asyncio
    import aiortc
    from unittest.mock import AsyncMock
    from consoleagent import webrtc
    sdp = ('v=0\r\no=- 0 0 IN IP4 0.0.0.0\r\ns=-\r\nt=0 0\r\n'
           'm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtpmap:96 VP8/90000\r\n')
    peer = NS(on=lambda *_: lambda f: f, addTrack=lambda _: NS(transport=NS()),
              setRemoteDescription=AsyncMock(), createAnswer=AsyncMock(return_value=NS(sdp=sdp, type='answer')),
              close=AsyncMock())
    async def local(answer): peer.localDescription = answer
    peer.setLocalDescription = local
    monkeypatch.setattr(aiortc, 'RTCPeerConnection', lambda _: peer)
    seen = []
    monkeypatch.setattr(webrtc, 'observe_sender', lambda sender, metrics, factory: seen.append(metrics) or False)
    d = VideoDiagnostics() if enabled else None
    if enabled: d.au(True)  # stale data from before browser attachment must not enter the window
    link = NS(running=True, video_fps=30, video_frame=lambda: None, video_diagnostics=d)
    hub = webrtc.WebRtcHub(audio=False, video_diagnostics_enabled=enabled)
    await hub.answer('synthetic', 'synthetic', dict(sdp=sdp, type='offer'), link)
    entry = hub.peers['synthetic']
    task = entry.get('video_diagnostics_task')
    assert seen[0].diagnostics is d
    if enabled:
        assert task is not None and not task.done()
        assert all(v is None for v in d.snapshot().values())
    else:
        assert task is None
    await hub.close('synthetic')
    await entry['closing_task']
    await asyncio.sleep(0)
    if enabled: assert task.cancelled()
