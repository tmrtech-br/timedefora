"""O registro precisa mostrar quais otimizações estão ativas, e o coletor precisa aceitar esses campos."""
import json
import sys
from fractions import Fraction
from pathlib import Path

import av
from aiortc.rtcrtpparameters import RTCRtpCodecParameters

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from consoleagent.media_telemetry import ObservedEncoder, VideoTelemetry  # noqa: E402
from consoleagent.video_encoder import encoder_for  # noqa: E402

MONITOR = Path(__file__).resolve().parents[2] / 'docs/evidencias/desempenho-20261128/monitor.py'


def _row(limit):
    codec = RTCRtpCodecParameters(mimeType='video/H264', clockRate=90000)
    metrics = VideoTelemetry()
    encoder = ObservedEncoder(encoder_for(codec, 4000, preset='veryfast', limit_bitrate=limit), metrics)
    frame = av.VideoFrame(64, 64, 'yuv420p')
    for plane in frame.planes:
        plane.update(bytes([128]) * plane.buffer_size)
    frame.pts, frame.time_base = 0, Fraction(1, 30)
    encoder.encode(frame)
    return metrics.snapshot(10)


def test_registro_informa_limite_de_taxa():
    assert _row(True)['limite_taxa'] is True
    assert _row(False)['limite_taxa'] is False


def test_coletor_aceita_todos_os_campos_do_registro():
    source = MONITOR.read_text(encoding='utf-8')
    start = source.index('METRICS_FIELDS')
    allowed = source[start:source.index('))', start)]
    from consoleagent.media_telemetry import NetworkTelemetry
    rede = NetworkTelemetry(1).snapshot(None)
    for key in [*_row(True), *rede, 'aparelho', 'decoder', 'fps_recebido', 'rota_ice', 'ctr_nativo']:
        assert f"'{key}'" in allowed, key
    json.dumps(_row(True))
