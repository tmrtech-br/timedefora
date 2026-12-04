"""MEL-0062: numeric evidence only; isolated fake transport and clock."""
import asyncio
import json
import struct
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from pyremoteplay.control_trace import ControlTrace, RECORD, MAX_BYTES, AXES
from pyremoteplay.stream_packets import FeedbackPacket, ControllerState, StickState
from pyremoteplay.stream import RPStream
from remoteplay.media.webrtc_control import ControlChannel


def records(producer):
    return list(RECORD.iter_unpack(producer.buffer[:producer.used]))


def trace(**kwargs):
    clock = NS(now=1_000_000_000)
    return ControlTrace(clock=lambda: clock.now, **kwargs), clock


def state(seq=1):
    return dict(type='state', seq=seq, axes=dict(zip(AXES, (1, -.5, 0, -1))), buttons=[])


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv('CONTROL_TRACE_ENABLED', raising=False)
    assert ControlTrace.from_environment() is None
    channel = ControlChannel(Mock())
    assert channel.control_trace is None
    assert channel.submit(json.dumps(state()))
    assert channel.accepted == 1


@pytest.mark.parametrize('enabled', ['false', '1', 'yes', ''])
def test_opt_in_is_explicit(monkeypatch, enabled):
    monkeypatch.setenv('CONTROL_TRACE_ENABLED', enabled)
    assert ControlTrace.from_environment() is None


def test_time_size_saturation_and_numeric_export(tmp_path):
    evidence, clock = trace(max_bytes=6 * RECORD.size)
    for i in range(5):
        evidence.receive(state(), i + 1)
        evidence.sent((i, 1, 2, 3, 4), 2)
    assert evidence.rx.dropped == evidence.tx.dropped == 3
    assert len(records(evidence.rx)) == len(records(evidence.tx)) == 2
    clock.now += 120_000_000_000
    evidence.receive(state(), 100)
    assert evidence.rx.dropped == 3  # expiry is distinct from saturation
    path = evidence.export(tmp_path)
    rows = list(RECORD.iter_unpack(path.read_bytes()))
    assert path.stat().st_size == 6 * RECORD.size
    assert [(r[1], r[2]) for r in rows if r[1] in (9, 10)] == [(9, 3), (10, 3)]
    assert all(isinstance(value, (int, float)) for row in rows for value in row)
    assert evidence.export(tmp_path) is None


def test_exact_time_boundary_and_hard_limits(tmp_path):
    evidence, clock = trace()
    assert len(evidence.rx.buffer) + len(evidence.tx.buffer) + 2 * RECORD.size <= MAX_BYTES
    clock.now = evidence.deadline - 1
    evidence.receive(state(), 2**53)
    clock.now += 1
    evidence.receive(state(), 2)
    assert len(records(evidence.rx)) == 1
    assert records(evidence.rx)[0][2] == 2**53
    assert evidence.export(tmp_path).stat().st_size <= MAX_BYTES
    for kwargs in ({'seconds': 121}, {'seconds': 0}, {'max_bytes': MAX_BYTES + 1}, {'max_bytes': 1}):
        with pytest.raises(ValueError):
            ControlTrace(**kwargs)


def test_busy_export_never_waits_and_counts_drop():
    evidence, _ = trace()
    with evidence.rx.lock:
        evidence.receive(state(), 1)
    assert evidence.rx.dropped == 1
    assert evidence.rx.used == 0


def test_rx_sequences_masks_and_no_stale_or_invalid_data():
    evidence, _ = trace()
    channel = ControlChannel(Mock(), control_trace=evidence)
    assert channel.submit(json.dumps(state(7)))
    assert not channel.submit(json.dumps(state(6)))
    assert not channel.submit('invalid')
    assert channel.submit(json.dumps(dict(type='axis', name='right_y', value=.5)))
    assert channel.submit(json.dumps(dict(type='button', name='cross', pressed=True)))
    rows = records(evidence.rx)
    assert len(rows) == 2
    assert rows[0][2:4] == (7, 0)
    assert rows[0][4:8] == (1, -.5, 0, -1)
    assert rows[0][8] == 31
    assert rows[1][2] == 0 and rows[1][8] == 8
    assert rows[1][4:8] == (0, 0, 0, .5)


class Cipher:
    key_pos = 0
    def encrypt(self, payload):
        return bytes(v ^ 0xAA for v in payload)
    def get_gmac(self, data):
        return bytes(4)
    def advance_key_pos(self, count):
        self.key_pos += count


@pytest.mark.parametrize('host_type', ['PS4', 'PS5'])
@pytest.mark.parametrize('values', [(1., -1., .5, -.5), (0., 0., 0., 0.), (-.25, .25, -1., 1.)])
def test_actual_serialized_axes_encrypted_transport_and_no_pack_only_tx(host_type, values):
    evidence, _ = trace()
    pad = ControllerState(left=StickState(*values[:2]), right=StickState(*values[2:]))
    packet = lambda: FeedbackPacket(FeedbackPacket.Type.STATE, sequence=65535, state=pad, host_type=host_type)
    plain = packet().bytes()
    expected = struct.unpack_from('!hhhh', plain, 29)
    data = packet().bytes(Cipher(), True, control_trace=evidence)
    assert data == packet().bytes(Cipher(), True)  # wire format and cipher calls preserved
    assert data[29:37] != plain[29:37]
    assert evidence.tx.used == 0  # packing cannot establish transport
    protocol = RPStream.Protocol(NS(stop_event=asyncio.Event()))
    protocol.transport = NS(is_closing=lambda: False, sendto=Mock())
    protocol._sendto(data, ('127.0.0.1', 9296))
    assert protocol.transport.sendto.call_args.args[0] is data
    rows = records(evidence.tx)
    assert [r[1] for r in rows] == [2, 3]
    assert all(r[2] == 0 and r[3] == 65535 and r[4:8] == expected and r[8] == 47 for r in rows)


def test_transport_failure_has_no_success_record():
    evidence, _ = trace()
    data = FeedbackPacket(FeedbackPacket.Type.STATE, sequence=3, state=ControllerState()).bytes(control_trace=evidence)
    protocol = RPStream.Protocol(NS(stop_event=asyncio.Event()))
    protocol._fail = Mock()
    protocol.transport = NS(is_closing=lambda: False, sendto=Mock(side_effect=OSError()))
    with pytest.raises(ConnectionError):
        protocol._sendto(data, ('127.0.0.1', 9296))
    assert [r[1] for r in records(evidence.tx)] == [2, 4]


@pytest.mark.asyncio
async def test_close_isolation_and_late_queued_send(tmp_path):
    first, _ = trace()
    second, _ = trace()
    old = ControlChannel(Mock(), control_trace=first)
    old.trace_directory = tmp_path
    new = ControlChannel(Mock(), control_trace=second)
    assert old.submit(json.dumps(state(1)))
    await old.stop()
    assert first.closed and first.exported
    assert not old.submit(json.dumps(state(2)))
    first.sent((0, 0, 0, 0, 0), 2)
    assert first.tx.used == 0
    assert new.submit(json.dumps(state(3)))
    assert records(second.rx)[0][2] == 3
    assert not second.closed
    await old.stop()
    assert len(list(tmp_path.glob('*.bin'))) == 1


@pytest.mark.asyncio
async def test_stream_stop_closes_evidence():
    evidence, _ = trace()
    stream = object.__new__(RPStream)
    stream.control_trace = evidence
    stream._stop_event = asyncio.Event()
    stream._protocol = None
    stream._cb_stop = None
    stream.stop()
    assert evidence.closed


@pytest.mark.asyncio
async def test_disabled_and_enabled_preserve_commands_and_queue(tmp_path):
    channels = []
    for enabled in (False, True):
        evidence, _ = trace()
        seen = []
        channel = ControlChannel(seen.append, control_trace=evidence if enabled else None)
        channel.trace_directory = tmp_path
        for i in range(1, 6):
            channel.submit(json.dumps(state(i)))
        channel._apply_batch([channel.queue.get_nowait()])
        channels.append((channel, seen))
        await channel.stop()
    assert channels[0][1] == channels[1][1]
    assert channels[0][0].last_seq == channels[1][0].last_seq
    assert channels[0][0].accepted == channels[1][0].accepted


@pytest.mark.parametrize('kind', ['direct', 'psn'])
def test_webrtc_binding_is_per_stream_and_disabled_is_noop(monkeypatch, kind):
    from consoleagent.webrtc import _control_trace_for_link
    stream = NS(control_trace=None)
    controller = NS(_session=NS(stream=stream))
    link = NS(device=NS(controller=controller)) if kind == 'direct' else NS(_controller=controller)
    monkeypatch.delenv('CONTROL_TRACE_ENABLED', raising=False)
    assert _control_trace_for_link(link) is None
    assert stream.control_trace is None
    monkeypatch.setenv('CONTROL_TRACE_ENABLED', 'true')
    first = _control_trace_for_link(link)
    assert first is stream.control_trace
    second = _control_trace_for_link(link)
    assert first.closed and not second.closed and second is stream.control_trace
    assert _control_trace_for_link(NS()) is None


@pytest.mark.asyncio
async def test_worker_exit_exports_even_after_ingress_shutdown(tmp_path):
    evidence, _ = trace()
    channel = ControlChannel(Mock(), control_trace=evidence).start()
    channel.trace_directory = tmp_path
    channel.submit(json.dumps(state()))
    channel.closed = True
    await channel.worker
    assert evidence.closed and evidence.exported
    assert len(list(tmp_path.glob('*.bin'))) == 1


@pytest.mark.asyncio
async def test_export_failure_does_not_break_session_stop(tmp_path):
    evidence, _ = trace()
    channel = ControlChannel(Mock(), control_trace=evidence)
    directory = tmp_path / 'file'
    directory.write_bytes(b'')
    channel.trace_directory = directory
    await channel.stop()
    assert channel.trace_export_error and evidence.closed


def test_stream_feedback_reaches_transport_with_exact_metadata():
    evidence, _ = trace()
    stream = object.__new__(RPStream)
    stream.control_trace = evidence
    stream._stop_event = asyncio.Event()
    stream._session = NS(type='PS5')
    stream._cipher = Cipher()
    stream._host, stream._port = '127.0.0.1', 9296
    stream._protocol = RPStream.Protocol(stream)
    stream._protocol.transport = NS(is_closing=lambda: False, sendto=Mock())
    # Exercise serialization/send path; no event loop scheduling in this offline test.
    stream._protocol.on_loop = lambda callback, *args: callback(*args)
    stream._send_feedback(FeedbackPacket.Type.STATE, 42, b'', ControllerState(right=StickState(1., -1.)))
    assert records(evidence.tx)[0][3:8] == (42, 0, 0, 32767, -32767)


def test_known_sequence_overflow_is_preserved():
    with pytest.raises(struct.error):
        FeedbackPacket(FeedbackPacket.Type.STATE, sequence=65536, state=ControllerState()).bytes()


def test_observer_does_not_introduce_overflow_before_existing_filter():
    evidence, _ = trace()
    evidence.snapshot(65536, ControllerState(), [None] * 4)
    evidence.loop_started(65536, ControllerState())
    assert evidence.tx.used == 0



def test_hooks_have_no_file_io_or_blocking_lock(monkeypatch):
    import builtins
    evidence, _ = trace()
    channel = ControlChannel(Mock(), control_trace=evidence)
    def forbidden(*args, **kwargs):
        raise AssertionError('I/O or waiting in hook')
    monkeypatch.setattr(builtins, 'open', forbidden)
    monkeypatch.setattr('time.sleep', forbidden)
    assert channel.submit(json.dumps(state()))
    packet = FeedbackPacket(FeedbackPacket.Type.STATE, sequence=1, state=ControllerState())
    data = packet.bytes(Cipher(), True, control_trace=evidence)
    protocol = RPStream.Protocol(NS(stop_event=asyncio.Event()))
    protocol.transport = NS(is_closing=lambda: False, sendto=Mock())
    protocol._sendto(data, ('127.0.0.1', 9296))
    assert len(records(evidence.rx)) == 1 and len(records(evidence.tx)) == 2



def test_packet_queued_before_replacement_cannot_enter_new_trace():
    old, _ = trace()
    new, _ = trace()
    data = FeedbackPacket(FeedbackPacket.Type.STATE, sequence=9, state=ControllerState()).bytes(control_trace=old)
    old.close()
    protocol = RPStream.Protocol(NS(control_trace=new, stop_event=asyncio.Event()))
    protocol.transport = NS(is_closing=lambda: False, sendto=Mock())
    protocol._sendto(data, ('127.0.0.1', 9296))
    assert old.tx.used == new.tx.used == 0
    assert protocol.transport.sendto.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('threaded', [False, True])
async def test_full_pipeline_origins_and_unchanged_wire(threaded):
    from pyremoteplay.controller import Controller
    outputs = []
    for enabled in (False, True):
        evidence, clock = trace()
        stream = object.__new__(RPStream)
        stream.control_trace = evidence if enabled else None
        stream._stop_event = asyncio.Event()
        stream._session = NS(type='PS5', loop=asyncio.get_running_loop())
        stream._cipher = Cipher()
        stream._host, stream._port = '127.0.0.1', 9296
        stream._protocol = RPStream.Protocol(stream)
        sent = []
        stream._protocol.transport = NS(is_closing=lambda: False,
                                        sendto=lambda data, addr: sent.append(bytes(data)))
        pad = Controller(NS(is_ready=True, is_stopped=False, stream=stream))
        calls = []
        def apply(command):
            calls.append(dict(command))
            stick, axis = command['name'].split('_')
            pad.stick(stick, axis=axis, value=command['value'])
        channel = ControlChannel(apply, control_trace=stream.control_trace)
        for seq, name, value in ((10, 'left_x', 1), (11, 'right_y', -.5), (12, 'left_x', 0)):
            assert channel.submit(json.dumps(dict(type='axis', name=name, value=value, seq=seq)))
            clock.now += 1_000_000
            channel._apply_batch([channel.queue.get_nowait()])
            channel.pending.clear()  # the worker clears markers when draining a batch
            clock.now += 2_000_000
            if threaded:
                await asyncio.to_thread(pad.update_sticks)
            else:
                pad.update_sticks()
        outputs.append((sent, calls, stream._cipher.key_pos))
        if enabled:
            rx, tx = records(evidence.rx), records(evidence.tx)
            assert [r[1] for r in rx] == [1, 5] * 3
            assert [r[1] for r in tx if r[1] != 8] == [6, 7, 2, 3] * 3
            origins = [r for r in tx if r[1] == 8 and r[3] == 1]
            assert {(r[2], r[8] & 15) for r in origins} == {(10, 1), (11, 8)}
            summary = evidence.summary()
            assert summary['inicio'] == 2 and summary['soltura'] == 1
            assert summary['atrasos']['rx_aplicacao']['media_ms'] == 1
            assert summary['atrasos']['rx_snapshot_soltura']['n'] == 1
            assert summary['atrasos']['snapshot_loop']['n'] == 3
            assert summary['atrasos']['loop_tx']['n'] == 3
    assert outputs[0] == outputs[1]


def test_disabled_hooks_do_not_call_trace_or_change_callbacks(monkeypatch):
    from pyremoteplay.controller import Controller
    def forbidden(*args, **kwargs):
        raise AssertionError('disabled trace hook called')
    for name in ('receive', 'applied', 'snapshot', 'loop_started', 'sent'):
        monkeypatch.setattr(ControlTrace, name, forbidden)
    send = Mock()
    pad = Controller(NS(is_ready=True, is_stopped=False, stream=NS(send_feedback=send)))
    commands = []
    channel = ControlChannel(commands.append)
    assert channel.submit(json.dumps(state(1)))
    channel._apply_batch([channel.queue.get_nowait()])
    assert len(commands) == 4
    assert all(set(c) == {'type', 'name', 'value'} for c in commands)
    pad.stick('left', axis='x', value=.5)
    pad.update_sticks()
    pad.update_sticks()
    assert send.call_count == 1


def test_origin_latency_is_first_snapshot_only_and_survives_window_boundary():
    evidence, clock = trace()
    command = dict(type='axis', name='left_x', value=1)
    evidence.receive(command, 10)
    assert evidence.summary()['inicio'] == 1
    clock.now += 1_000_000
    evidence.applied(command, 10)
    pad = ControllerState(left=StickState(1, 0))
    origins = [(evidence.origin_token, 10, pad.left.x), None, None, None]
    clock.now += 1_000_000
    evidence.snapshot(1, pad, origins)
    clock.now += 1_000_000
    evidence.snapshot(2, pad, origins)
    row = evidence.summary()
    assert row['atrasos']['rx_snapshot_inicio'] == dict(n=1, media_ms=2., max_ms=2.)
    replacement, _ = trace()
    replacement.snapshot(3, pad, origins)
    assert [r[1] for r in records(replacement.tx)] == [6]


def test_lease_release_has_unknown_origin_and_unchanged_callbacks():
    from pyremoteplay.controller import Controller
    evidence, _ = trace()
    pad = Controller(NS(stream=NS(control_trace=evidence)))
    calls = []
    def apply(command):
        calls.append(dict(command))
        pad.stick('left', axis='x', value=command['value'])
    channel = ControlChannel(apply, control_trace=evidence)
    channel.submit(json.dumps(dict(type='axis', name='left_x', value=1, seq=10)))
    channel._apply_batch([channel.queue.get_nowait()])
    channel.control_received['axis', 'left_x'] -= 1
    channel._expire()
    assert [c['value'] for c in calls] == [1, 0]
    assert pad._trace_origins[0][1] is None
