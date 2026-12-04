"""MEL-0062: isolated source sampling, no console or network."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from consoleagent.media_telemetry import SourceTelemetry, VideoTelemetry


def record(metrics, receiver, sequence):
    metrics.record((receiver, sequence, 1.), 2., 2.01, 2.03, 2.04)


def test_frozen_frame_counts_no_new_frames_after_first_across_windows():
    metrics, receiver = SourceTelemetry(), object()
    record(metrics, receiver, 1)
    assert metrics.snapshot(10)['quadros_novos'] == 1
    for _ in range(20):
        record(metrics, receiver, 1)
    row = metrics.snapshot(10)
    assert row['quadros_novos'] == row['fps_novos'] == 0
    assert row['quadros_repetidos'] == 20
    assert row['quadros_omitidos'] == 0
    assert row['executor_espera_media_ms'] == 10
    assert row['captura_media_ms'] == 20
    assert row['retorno_loop_media_ms'] == 10
    assert row['origem_idade_media_ms'] == 1030


def test_sequence_gaps_unknown_and_receiver_replacement():
    metrics, receiver = SourceTelemetry(), object()
    record(metrics, receiver, 40)
    record(metrics, receiver, 44)
    metrics.record(None, 2, 2.01, 2.02, 2.03)
    record(metrics, object(), 1)
    row = metrics.snapshot(10)
    assert row['quadros_novos'] == 3
    assert row['quadros_omitidos'] == 3
    assert row['quadros_origem_desconhecida'] == 1
    assert len(metrics.samples) == 0


def test_existing_output_fps_is_preserved():
    metrics = VideoTelemetry()
    metrics.source = SourceTelemetry()
    for _ in range(20):
        metrics.record_output([b'abc'])
    record(metrics.source, object(), 1)
    row = metrics.snapshot(10)
    assert row['fps_enviado'] == 2
    assert row['fps_novos'] == .1


def test_unknown_sample_prevents_claiming_exact_omissions():
    metrics, receiver = SourceTelemetry(), object()
    record(metrics, receiver, 1)
    metrics.record(None, 2, 2.01, 2.02, 2.03)
    record(metrics, receiver, 4)
    assert metrics.snapshot(10)['quadros_omitidos'] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled', [False, True])
async def test_track_preserves_pixels_telemetry_and_monotonic_pts(monkeypatch, enabled):
    import av
    from fractions import Fraction
    from consoleagent.links import _make_receiver
    from consoleagent.webrtc import make_link_video_track
    monkeypatch.setenv('CONTROL_TRACE_ENABLED', str(enabled).lower())
    receiver = _make_receiver(object)
    frame = av.VideoFrame(64, 64, 'yuv420p')
    for plane in frame.planes:
        plane.update(bytes([128]) * plane.buffer_size)
    before = [bytes(plane) for plane in frame.planes]
    receiver.handle_video(frame)
    link = NS(receiver=receiver, running=True, video_fps=30,
              video_frame=Mock(return_value=frame))
    track = make_link_video_track(link)
    track.next_timestamp = Mock(side_effect=AssertionError('arrival must drive decoded video'))
    previous = -1
    for _ in range(3):
        result = await track.recv()
        assert result is frame
        assert result.pts > previous and result.time_base == Fraction(1, 90000)
        previous = result.pts
        assert [bytes(plane) for plane in result.planes] == before
    link.video_frame.assert_not_called()
    assert len(track.sent) == 3
    if enabled:
        row = track.source_metrics.snapshot(10)
        assert row['quadros_novos'] == 1 and row['quadros_repetidos'] == 2
    else:
        assert track.source_metrics is None and receiver._video_evidence is None
    track.stop()
