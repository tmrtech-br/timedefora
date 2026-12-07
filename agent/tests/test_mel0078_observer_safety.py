from types import SimpleNamespace as NS
import pytest
from consoleagent.media_telemetry import ObservedEncoder, VideoTelemetry, VideoDiagnostics

@pytest.mark.parametrize('context', [None, NS(name='libx264'), NS(name='libx264', width=16, height=16)])
def test_partial_context_preserves_encode(context):
    class Encoder:
        codec = context
        def encode(self, frame, key):
            return ([b'payload'], 1)
    metrics = VideoTelemetry()
    metrics.diagnostics = VideoDiagnostics()
    assert ObservedEncoder(Encoder(), metrics).encode(NS(width=16, height=16), True) == ([b'payload'], 1)

def test_measurement_failure_preserves_output():
    class Encoder:
        __slots__ = ()
        def encode(self, frame, key):
            return ([b'payload'], 1)
    metrics = VideoTelemetry()
    metrics.diagnostics = VideoDiagnostics()
    def fail(*args):
        raise RuntimeError('measurement')
    metrics.record_encode = fail
    assert ObservedEncoder(Encoder(), metrics).encode(object()) == ([b'payload'], 1)
