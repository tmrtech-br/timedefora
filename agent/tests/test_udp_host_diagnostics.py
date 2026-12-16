from unittest.mock import Mock

from consoleagent.media_telemetry import VideoDiagnostics
from consoleagent.perf_diagnostics import PerformanceDiagnostics
from consoleagent.udp_diagnostics import UdpHostDiagnostics, _UdpStats


def test_host_deltas_and_elapsed():
    now = [10.0]
    read = Mock(side_effect=[dict(in_datagrams=100, in_errors=4, no_ports=2),
                            dict(in_datagrams=150, in_errors=7, no_ports=3)])
    probe = UdpHostDiagnostics(reader=read, clock=lambda: now[0])
    now[0] = 20.0
    row = probe.snapshot()
    assert row == dict(scope='host_ipv4', source='GetUdpStatistics', status='ok',
        window_start_s=10.0, window_end_s=20.0, in_datagrams_delta=50,
        in_errors_delta=3, no_ports_delta=1, socket_drops=None, rcvbuf_errors=None)
    assert read.call_count == 2


def test_error_rebaselines_without_fabricated_zero():
    sample = dict(in_datagrams=100, in_errors=4, no_ports=2)
    read = Mock(side_effect=[sample, OSError(), sample, sample,
                            dict(in_datagrams=1, in_errors=0, no_ports=0)])
    probe = UdpHostDiagnostics(reader=read)
    assert probe.snapshot()['status'] == 'unavailable'
    assert probe.snapshot()['in_errors_delta'] is None
    assert probe.snapshot()['in_errors_delta'] == 0
    row = probe.snapshot()
    assert row['status'] == 'counter_reset_or_wrap'
    assert row['in_errors_delta'] is None


def test_non_windows_and_layout(monkeypatch):
    import ctypes
    from consoleagent import udp_diagnostics
    monkeypatch.setattr(udp_diagnostics.sys, 'platform', 'linux')
    assert ctypes.sizeof(_UdpStats) == 20
    assert UdpHostDiagnostics().snapshot()['status'] == 'unavailable'


def test_windows_abi_and_error(monkeypatch):
    from consoleagent import udp_diagnostics
    monkeypatch.setattr(udp_diagnostics.sys, 'platform', 'win32')
    def fill(pointer):
        pointer._obj.in_datagrams = 13
        pointer._obj.in_errors = 2
        pointer._obj.no_ports = 1
        return 0
    api = Mock(side_effect=fill)
    monkeypatch.setattr(udp_diagnostics.ctypes, 'WinDLL', lambda name: Mock(GetUdpStatistics=api), raising=False)
    read = udp_diagnostics._windows_reader()
    assert read() == dict(in_datagrams=13, in_errors=2, no_ports=1)
    assert len(api.argtypes) == 1
    api.side_effect = None
    api.return_value = 5
    import pytest
    with pytest.raises(OSError):
        read()


def test_video_and_perf_only_read_with_video_diagnostics(monkeypatch, tmp_path):
    from consoleagent import udp_diagnostics
    factory = Mock(return_value=Mock(snapshot=Mock(return_value={'status': 'ok'})))
    monkeypatch.setattr(udp_diagnostics, 'UdpHostDiagnostics', factory)
    assert 'udp_host' not in VideoDiagnostics().snapshot()
    perf = PerformanceDiagnostics(tmp_path, 'ps5', flags={'video_diagnostics': False})
    assert 'udp_host' not in perf.snapshot()
    factory.assert_not_called()
    assert VideoDiagnostics(udp_host=True).snapshot()['udp_host']['status'] == 'ok'
    perf = PerformanceDiagnostics(tmp_path, 'ps5', flags={'video_diagnostics': True})
    assert perf.snapshot()['udp_host']['status'] == 'ok'
