"""Offline: fila UDP da aplicação; nenhum socket/console real."""
import logging
from types import SimpleNamespace as NS

import pytest

from consoleagent.video_quality import resolve_console_flag
from remoteplay.remote.stun import _Dispatcher, StunClient


@pytest.mark.parametrize('value,expected', [(0, 0), (128, 128), (1024, 1024),
    (8192, 8192), (127, 0), (8193, 0), (True, 0), ('1024', 0), (1024.0, 0), (None, 0)])
def test_strict_local_flag(value, expected, caplog):
    cfg = NS(consoles={'uuid': {'peer_queue_size': value},
                      'alias': {'peer_queue_size': 4096}})
    assert resolve_console_flag(cfg, 'uuid', {'console_identifier': 'alias'}, 'peer_queue_size') == expected
    invalid = type(value) is not int or value != 0 and not 128 <= value <= 8192
    assert [r.message for r in caplog.records] == (['peer_queue_size'] if invalid else [])


def test_missing_and_aliases():
    cfg = NS(consoles={'alias': {'peer_queue_size': 1024}, 'name': {'peer_queue_size': 4096}})
    assert resolve_console_flag(cfg, 'uuid', {}, 'peer_queue_size') == 0
    assert resolve_console_flag(cfg, 'uuid', {'console_identifier': 'alias'}, 'peer_queue_size') == 1024
    assert resolve_console_flag(cfg, 'uuid', {'console_name': 'name'}, 'peer_queue_size') == 0
    assert resolve_console_flag(cfg, 'uuid', {'console_name': 'name', 'console_name_unique': True}, 'peer_queue_size') == 4096


def fill(dispatcher, count):
    for i in range(count):
        dispatcher.datagram_received(i.to_bytes(4, 'big'), ('offline', 0))


@pytest.mark.parametrize('options', [{}, {'peer_queue_size': 0}])
def test_default_preserves_drop_oldest_and_no_measurement(caplog, options):
    with caplog.at_level(logging.INFO):
        d = _Dispatcher(**options)
        fill(d, 4097)
    assert d.peer_packets.maxsize == 4096 and d.dropped == 1
    assert d.peer_packets.get_nowait()[0] == (1).to_bytes(4, 'big')
    assert d.take_peer_queue_snapshot() is None
    assert 'peer_queue aplicado' not in caplog.text


@pytest.mark.parametrize('size', [128, 1024, 4096, 8192])
def test_on_applies_and_counts_every_drop(size, caplog):
    with caplog.at_level(logging.INFO):
        d = _Dispatcher(peer_queue_size=size, diagnostics=True)
        fill(d, size + 7)
    row = d.take_peer_queue_snapshot()
    assert row == dict(capacity=size, depth_max=size, dropped_total=7, dropped_delta=7, status='ok')
    assert caplog.text.count(f'peer_queue aplicado pedido={size}') == 1
    assert 'offline' not in str(row)
    for _ in range(size):
        d.peer_packets.get_nowait()
    assert d.take_peer_queue_snapshot()['dropped_delta'] == 0
    assert d.take_peer_queue_snapshot()['depth_max'] == 0


def test_counter_exceeds_uint32_and_reset_never_becomes_negative():
    d = _Dispatcher(peer_queue_size=128, diagnostics=True)
    d.dropped = 2**32 - 1
    assert d.take_peer_queue_snapshot()['dropped_total'] == 2**32 - 1
    fill(d, 130)
    assert d.take_peer_queue_snapshot()['dropped_delta'] == 2
    d.dropped = 1
    row = d.take_peer_queue_snapshot()
    assert row['status'] == 'counter_reset_or_wrap' and row['dropped_delta'] is None
    assert d.take_peer_queue_snapshot()['dropped_delta'] == 0


@pytest.mark.parametrize('value', [True, '1024', 1024.0, -1, 127, 8193])
def test_dispatcher_defensive_validation(value, caplog):
    d = _Dispatcher(peer_queue_size=value)
    assert d.peer_packets.maxsize == 4096
    assert [r.message for r in caplog.records] == ['peer_queue_size']


def test_stun_client_default_queue_without_opening_socket():
    assert StunClient()._make_dispatcher().peer_packets.maxsize == 4096


def test_stun_client_forwards_options_without_opening_socket():
    client = StunClient(peer_queue_size=1024, diagnostics=True)
    d = client._make_dispatcher()
    fill(d, 1025)
    client._protocol = d
    assert client.take_peer_queue_snapshot()['dropped_delta'] == 1


@pytest.mark.parametrize('enabled', [False, True])
def test_perf_exports_queue_and_collection_cost_only_with_video_diagnostics(tmp_path, enabled):
    import json
    from consoleagent.perf_diagnostics import PerformanceDiagnostics
    d = _Dispatcher(peer_queue_size=128, diagnostics=True)
    fill(d, 135)
    calls = []
    def snapshot():
        calls.append(True)
        return d.take_peer_queue_snapshot()
    perf = PerformanceDiagnostics(tmp_path, 'ps5', flags={'video_diagnostics': enabled})
    perf._receiver = NS(peer_queue_snapshot=snapshot)
    process = NS(cpu_times=lambda: NS(user=4, system=2), threads=lambda: [], num_threads=lambda: 1)
    psutil = NS(cpu_count=lambda: 8, cpu_percent=lambda: 25,
                net_io_counters=lambda: NS(bytes_recv=200, bytes_sent=300))
    row, _ = perf._sample(process, psutil, (10, 5, {}, NS(bytes_recv=100, bytes_sent=100)), 12)
    exported = json.loads(row['video_diagnostics_json'])
    if enabled:
        assert calls == [True]
        assert exported['peer_queue']['dropped_delta'] == 7
        assert exported['peer_queue']['depth_max'] == 128
        assert exported['collector_snapshot_ms'] >= 0
        assert exported['collector_serialization_ms'] >= 0
    else:
        assert not calls
        assert not any(k in exported for k in ('peer_queue', 'collector_snapshot_ms', 'collector_serialization_ms'))


def test_serialization_duration_is_the_measured_pass(monkeypatch):
    import json
    from consoleagent import media_telemetry as m
    clock = iter([1.0, 1.005])
    monkeypatch.setattr(m.time, 'perf_counter', lambda: next(clock))
    row = {'au_complete': 30}
    encoded = m.serialize_video_diagnostics(row, measure=True)
    assert json.loads(encoded) == row == {'au_complete': 30, 'collector_serialization_ms': 5.0}
    assert m.serialize_video_diagnostics({}, measure=False) == '{}'


@pytest.mark.asyncio
async def test_udp_path_passes_queue_options_to_networks(monkeypatch):
    from contextlib import asynccontextmanager
    from remoteplay.psn import connection, network
    seen = []
    udp = NS(nat_kind='stable')
    @asynccontextmanager
    async def networks(**kw):
        seen.append(kw)
        yield [(udp, ())]
    @asynccontextmanager
    async def candidates(*a, **kw):
        assert kw['network'][0] is udp
        yield udp, {'connRequest': {}}
    async def select(*a):
        return {'type': 'LOCAL'}
    monkeypatch.setattr(network, 'open_networks', networks)
    monkeypatch.setattr(connection, 'open_control_candidates', candidates)
    monkeypatch.setattr(connection, 'select_control_candidate', select)
    async with connection._open_udp_path(None, None, None, 'PS5', None,
            NS(request={'connRequest': {}}), lambda *a: None,
            peer_options={'peer_queue_size': 1024, 'diagnostics': True}):
        pass
    assert seen == [dict(local_address=None, peer_queue_size=1024, diagnostics=True)]


@pytest.mark.asyncio
@pytest.mark.parametrize('options,expected', [({}, 4096), ({'peer_queue_size': 1024}, 1024)])
async def test_networks_creates_configured_dispatcher_without_sockets(monkeypatch, options, expected):
    from remoteplay.psn import network
    from remoteplay.remote.stun import Mapping
    seen = []
    class Udp(StunClient):
        def __init__(self, *, local_address, **kw):
            super().__init__(local_address=local_address, **kw)
            self.dispatcher = self._make_dispatcher()
            seen.append(self.dispatcher)
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def probe_many(self):
            return (Mapping('192.0.2.1', 1, 'a', 1), Mapping('192.0.2.1', 1, 'b', 1))
    monkeypatch.setattr(network, 'StunClient', Udp)
    async with network.open_networks(local_address='192.0.2.1', diagnostics=True, **options):
        assert seen[0].peer_packets.maxsize == expected
        fill(seen[0], expected + 2)
        assert seen[0].take_peer_queue_snapshot()['dropped_delta'] == 2


@pytest.mark.parametrize('enabled', [False, True])
def test_receiver_option_and_diagnostic_gate_survive_performance_replacement(enabled):
    from consoleagent.links import PsnLink, _make_receiver
    from pyremoteplay.receiver import AVReceiver
    link = PsnLink(video_diagnostics_enabled=enabled)
    link.peer_queue_size = 1024
    link.receiver = _make_receiver(AVReceiver, diagnostics=link.video_diagnostics)
    link._configure_receiver_socket()
    assert link.receiver.peer_queue_size == 1024
    link.receiver.video_diagnostics = object()  # performance também existe com diagnóstico off
    assert link.receiver.video_diagnostics_enabled is enabled


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled,platform', [(False, 'PS5'), (True, 'PS5'), (True, 'PS4')])
async def test_media_binds_only_enabled_ps5_and_cleans_up(monkeypatch, enabled, platform):
    import asyncio
    from unittest.mock import Mock
    from consoleagent.media_telemetry import VideoDiagnostics
    from remoteplay.psn import media
    class Session:
        is_stopped = False
        def __init__(self, *a, **kw): self._thread_executor = Mock()
        async def start_negotiated_stream(self, *a, **kw): pass
        def stop(self): self.is_stopped = True
    class Udp:
        transport = Mock()
        transport.is_closing.return_value = False
        def __init__(self): self.d = _Dispatcher(peer_queue_size=128, diagnostics=True)
        async def receive_peer_packet(self): await asyncio.Future()
        def take_peer_queue_snapshot(self): return self.d.take_peer_queue_snapshot()
    monkeypatch.setattr(media, 'Session', Session)
    monkeypatch.setattr(media, 'control_probe_responder', lambda *a: None)
    observer = VideoDiagnostics()
    receiver = NS(video_diagnostics_enabled=enabled, video_diagnostics=observer,
                  latest_video=object(), audio_snapshot=lambda: [object()])
    udp = Udp()
    async with media.open_ps4_media(udp, dict(addr='192.0.2.1', port=1), {}, {}, None,
                                  b'id', receiver, platform=platform):
        fill(udp.d, 132)
        row = observer.snapshot()
        if enabled and platform == 'PS5':
            assert row['peer_queue']['dropped_delta'] == 4
        else:
            assert 'peer_queue' not in row
    assert observer.peer_queue_snapshot is None
    assert getattr(receiver, 'peer_queue_snapshot', None) is None
