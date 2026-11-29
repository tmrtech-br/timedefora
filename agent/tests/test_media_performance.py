import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_telemetry_aggregates_without_copying_ice_addresses():
    from consoleagent.media_telemetry import VideoTelemetry, ice_route

    metric = VideoTelemetry()
    for ms in range(1, 21):
        metric.record_encode(ms / 1000, 1280, 720)
    metric.record_output([b'a' * 125, b'b' * 125])
    metric.record_output([])
    row = metric.snapshot(2)
    assert row['fps_enviado'] == 0.5
    assert row['bitrate_efetivo_bps'] == 1000
    assert row['encode_p95_ms'] == 19
    assert row['quadros_sem_payload'] == 1
    assert row['resolucao'] == [1280, 720]
    assert metric.snapshot(2)['fps_enviado'] == 0
    pair = SimpleNamespace(
        local_candidate=SimpleNamespace(type='host', host='endereco privado'),
        remote_candidate=SimpleNamespace(type='relay', host='endereco privado'),
    )
    ice = SimpleNamespace(_connection=SimpleNamespace(_nominated={1: pair}))
    assert ice_route(ice) == 'turn'
