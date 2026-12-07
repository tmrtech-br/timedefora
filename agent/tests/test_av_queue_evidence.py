"""MEL-0062: medição opcional da fila de pacotes de mídia antes da decodificação."""
import logging
from unittest.mock import Mock

from pyremoteplay import av


def handler(monkeypatch, enabled):
    monkeypatch.setenv('CONTROL_TRACE_ENABLED', 'true' if enabled else 'false')
    monkeypatch.setattr(av.Packet, 'parse', staticmethod(lambda msg, info: Mock(unit_index=0, name=msg)))
    h = av.AVHandler(Mock())
    h._handle = Mock()
    return h


def test_desligado_nao_mede(monkeypatch):
    h = handler(monkeypatch, False)
    h.add_packet(b'1')
    h.process_packet()
    assert h._evidence is None and not h._queued_at and h._handle.call_count == 1


def test_ligado_resume_fila_e_espera(monkeypatch, caplog):
    h = handler(monkeypatch, True)
    now = [100.0]
    monkeypatch.setattr(av.time, 'monotonic', lambda: now[0])
    h._evidence = av.QueueEvidence(lambda: now[0])
    for _ in range(3):
        h.add_packet(b'x')
    now[0] += 11
    with caplog.at_level(logging.INFO, 'consoleagent.media_telemetry'):
        h.process_packet()
    assert 'av_queue_metrics pacotes=1 fila_max=3 espera_media_ms=11000.0 espera_max_ms=11000.0' in caplog.text
    assert h._handle.call_count == 1 and len(h._queue) == 2
