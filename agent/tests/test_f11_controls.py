"""F1.1: concorrência e falhas de transporte simuladas, sem hardware."""
import asyncio
import json
import threading
from types import SimpleNamespace as NS
from unittest.mock import Mock
import random
import time
import math

import pytest

from pyremoteplay.controller import Controller
from consoleagent.links import DirectPad
from consoleagent.gamepad import GamepadUnavailable
from remoteplay.media.webrtc_control import ControlChannel


def state(seq=1, buttons=None):
    return dict(type='state', seq=seq, buttons=buttons or [],
                axes=dict(left_x=.5, left_y=-.5, right_x=.5, right_y=-.5))


def test_direct_state_is_atomic():
    controller = Controller(NS(is_ready=True, is_stopped=False, stream=NS(send_feedback=Mock())))
    pad = DirectPad(controller, robust_controls=True)
    controller._should_send.acquire(blocking=False)  # legacy initial semaphore credit
    pad.apply_state(state())
    assert controller._should_send.acquire(blocking=False)
    assert not controller._should_send.acquire(blocking=False)
    assert controller.stick_state.left.x == -controller.stick_state.left.y


@pytest.mark.asyncio
async def test_consumer_failure_closes_and_neutralizes():
    writes = []
    failures = []
    channel = ControlChannel(writes.append, robust_controls=True)
    channel.on_failure = lambda: failures.append(True)
    channel._apply_batch([state()])
    def crash(commands):
        raise RuntimeError('injected consumer failure')
    channel._apply_batch = crash
    channel.start()
    channel.submit(json.dumps(state(2)))
    await asyncio.sleep(.08)
    assert channel.closed
    assert not channel.submit(json.dumps(state(3)))
    assert all(v == 0 for v in writes[-1]['axes'].values())
    assert failures == [True]
    await channel.stop()


def test_10000_stick_updates_never_tear():
    samples = []
    def send(kind, seq, *, state):
        samples.append((state.left.x, state.left.y, state.right.x, state.right.y))
    controller = Controller(NS(is_ready=True, is_stopped=False, stream=NS(send_feedback=send)))
    ready = threading.Event()
    done = threading.Event()
    def reader():
        ready.set()
        while not done.is_set():
            controller.update_sticks()
    worker = threading.Thread(target=reader)
    worker.start()
    assert ready.wait(1)
    try:
        for i in range(10000):
            value = .5 if i % 2 else -.5
            controller.set_sticks((value, -value), (-value, value))
            if i % 100 == 0:
                time.sleep(0)
    finally:
        done.set()
        worker.join(2)
    assert not worker.is_alive()
    assert len(samples) > 10
    assert all(x == -y and rx == -ry and x == -rx for x, y, rx, ry in samples)


def test_1000_taps_with_exactly_five_percent_packet_loss(monkeypatch):
    clock = NS(now=1.)
    monkeypatch.setattr('pyremoteplay.controller.time', NS(monotonic=lambda: clock.now))
    losses = set(random.Random(1101).sample(range(8000), 400))
    received = NS(pressed=False, sent=0)
    def network(kind, seq, *, data):
        if received.sent not in losses:
            # CROSS is a three-byte event. History is newest first.
            received.pressed = data[2] == 255
        received.sent += 1
    controller = Controller(NS(is_ready=True, is_stopped=False, stream=NS(send_feedback=network)))
    controller.robust_controls = True
    stuck = 0
    for _ in range(1000):
        for action in ('press', 'release'):
            origin = clock.now
            controller.button('cross', action)
            for delay in (.051, .101, .201):
                clock.now = origin + delay
                controller._retry_events()
            clock.now += .001
        stuck += received.pressed
    assert received.sent == 8000
    assert stuck == 0


@pytest.mark.asyncio
async def test_five_consoles_submit_to_stream_p99_under_10ms():
    from concurrent.futures import ThreadPoolExecutor
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    video_gate = threading.Event()
    blocked_video = loop.run_in_executor(None, video_gate.wait)
    latencies = []
    channels, controllers, submitted = [], [], []
    for _ in range(5):
        timestamps = {}
        def send(kind, seq, *, state, timestamps=timestamps):
            if state.left.x in timestamps:
                latencies.append((time.perf_counter() - timestamps.pop(state.left.x)) * 1000)
        controller = Controller(NS(is_ready=True, is_stopped=False, stream=NS(send_feedback=send)))
        pad = DirectPad(controller, robust_controls=True)
        controller.start()
        controllers.append(controller)
        channels.append(ControlChannel(pad.apply_state, robust_controls=True).start())
        submitted.append(timestamps)
    try:
        for seq in range(1, 101):
            for channel, timestamps in zip(channels, submitted):
                command = state(seq)
                command['axes']['left_x'] = seq / 1000
                timestamps[int(seq / 1000 * 32767)] = time.perf_counter()
                channel.submit(json.dumps(command))
            await asyncio.sleep(.032)
        await asyncio.gather(*(channel.queue.join() for channel in channels))
    finally:
        video_gate.set()
        await blocked_video
        await asyncio.gather(*(channel.stop() for channel in channels))
        for controller in controllers:
            worker = controller._thread
            controller.stop()
            worker.join(1)
    assert len(latencies) >= 495, len(latencies)
    p99 = sorted(latencies)[math.ceil(len(latencies) * .99) - 1]
    print(f'F1.1 synthetic consoles=5 samples={len(latencies)} submit_to_stream_p99_ms={p99:.3f}')
    assert p99 <= 10, p99


def test_neutral_retries_failed_write():
    writes = []
    fail = False
    def write(command):
        nonlocal fail
        if fail:
            fail = False
            raise OSError('transient')
        writes.append(command)
    channel = ControlChannel(write, robust_controls=True)
    channel._apply_batch([state(buttons=['cross'])])
    fail = True
    channel._neutral()
    assert writes[-1]['buttons'] == []
    assert all(v == 0 for v in writes[-1]['axes'].values())
    assert not channel.dirty


def test_failed_button_attempt_remains_releasable():
    controller = Mock()
    controller.button.side_effect = [OSError('write may have reached console'), True]
    pad = DirectPad(controller, robust_controls=True)
    with pytest.raises(OSError):
        pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
    pad.apply_state(dict(state(), buttons=[], axes=dict.fromkeys(state()['axes'], 0)))
    assert controller.button.call_args.args == ('CROSS', 'release')
    assert not pad._pressed


def test_config_flag_is_local_boolean_and_default_off(tmp_path):
    from consoleagent.config import load, ConfigError
    path = tmp_path / 'local.json'
    config = dict(api_url='http://localhost', agent_token='test', api_to_agent_token='test', consoles={'console': {}})
    path.write_text(json.dumps(config))
    assert load(path).consoles['console'].get('controls_robust_enabled', False) is False
    config['consoles']['console']['controls_robust_enabled'] = 'true'
    path.write_text(json.dumps(config))
    with pytest.raises(ConfigError, match='controls_robust_enabled'):
        load(path)


@pytest.mark.asyncio
async def test_cancel_waits_for_inflight_write_before_neutral():
    entered, release = threading.Event(), threading.Event()
    writes = []
    def write(command):
        if any(command['axes'].values()):
            entered.set()
            assert release.wait(1)
        writes.append(command)
    channel = ControlChannel(write, robust_controls=True).start()
    channel.submit(json.dumps(state()))
    deadline = time.perf_counter() + 1
    while not entered.is_set() and time.perf_counter() < deadline:
        await asyncio.sleep(.001)
    assert entered.is_set()
    channel.worker.cancel()
    release.set()
    await channel.stop()
    assert any(writes[0]['axes'].values())
    assert not any(writes[-1]['axes'].values())


@pytest.mark.asyncio
async def test_neutral_failure_is_not_reported_as_successful_close():
    def unavailable(command):
        raise OSError('driver unavailable')
    channel = ControlChannel(unavailable, robust_controls=True).start()
    channel.submit(json.dumps(state()))
    await channel.queue.join()
    with pytest.raises(RuntimeError, match='Neutralização'):
        await channel.stop()
    assert channel.closed and channel.neutral_failed


@pytest.mark.asyncio
@pytest.mark.parametrize('error_type', [PermissionError, GamepadUnavailable])
async def test_revoked_or_absent_pad_finishes_neutral_close(error_type):
    revoked = False
    attempts = []
    def write(command):
        attempts.append(command)
        if revoked:
            raise error_type('controle revogado ou removido')
    channel = ControlChannel(write, robust_controls=True).start()
    channel.submit(json.dumps(state(buttons=['cross'])))
    await channel.queue.join()
    revoked = True
    await channel.stop()
    assert channel.closed and not channel.neutral_failed and not channel.dirty
    assert channel.executor is None
    assert attempts[-1]['buttons'] == [] and not any(attempts[-1]['axes'].values())


@pytest.mark.parametrize('error_type', [PermissionError, GamepadUnavailable])
def test_revoked_or_absent_pad_does_not_mark_active_write_successful(error_type):
    channel = ControlChannel(Mock(side_effect=error_type('offline')), robust_controls=True)
    channel._write_state(state(buttons=['cross']))
    assert channel.dirty and channel.applied[('button', 'cross')]


@pytest.mark.asyncio
@pytest.mark.parametrize('error_type', [PermissionError, GamepadUnavailable])
async def test_revoked_or_absent_pad_does_not_retain_peer(monkeypatch, error_type):
    from consoleagent import webrtc
    def no_video(*args, **kwargs):
        raise ValueError('offline video barrier')
    monkeypatch.setattr(webrtc, 'make_link_video_track', no_video)
    hub = webrtc.WebRtcHub(ice_servers=[])
    revoked = False
    def write(command):
        if revoked:
            raise error_type('pad revogado ou removido')
    with pytest.raises(ValueError, match='offline video barrier'):
        await hub._answer('c', 's', {}, NS(controls_robust_enabled=True), on_input=write)
    entry = hub.peers['c']
    control = entry['control']
    try:
        control.submit(json.dumps(state(buttons=['cross'])))
        await control.queue.join()
        revoked = True
        await hub.confirm_closed('c')
        assert not control.neutral_failed
        assert not entry.get('control_stop_terminal')
        assert not hub.peers and not hub._closing
    finally:
        await hub.confirm_closed('c')


def test_expired_state_is_neutralized_once_and_new_input_renews_lease(monkeypatch):
    clock = NS(now=1.)
    monkeypatch.setattr('remoteplay.media.webrtc_control.time', NS(monotonic=lambda: clock.now))
    writes = []
    channel = ControlChannel(writes.append, robust_controls=True)
    channel._apply_batch([state(buttons=['cross'])])
    clock.now += .351
    channel._expire()
    assert not writes[-1]['buttons'] and not any(writes[-1]['axes'].values())
    neutral_count = len(writes)
    for _ in range(20):
        clock.now += .05
        channel._expire()
    assert len(writes) == neutral_count
    assert not channel.control_received
    channel._apply_batch([state(2, ['cross'])])
    clock.now += .351
    channel._expire()
    assert len(writes) == neutral_count + 2


def test_failed_expiry_remains_retryable(monkeypatch):
    clock = NS(now=1.)
    monkeypatch.setattr('remoteplay.media.webrtc_control.time', NS(monotonic=lambda: clock.now))
    write = Mock()
    channel = ControlChannel(write, robust_controls=True)
    channel._apply_batch([state(buttons=['cross'])])
    write.side_effect = OSError('transient')
    clock.now += .351
    channel._expire()
    assert channel.dirty and channel.control_received
    write.side_effect = None
    clock.now += .05
    channel._expire()
    assert not channel.dirty and not channel.control_received


@pytest.mark.asyncio
async def test_full_queue_closes_channel_and_neutralizes():
    writes = []
    channel = ControlChannel(writes.append, robust_controls=True, max_queue=1)
    assert channel.submit(json.dumps(state(1, ['cross'])))
    assert not channel.submit(json.dumps(state(2)))
    assert channel.closed
    assert not channel.submit(json.dumps(state(3, ['circle'])))
    channel.start()
    await channel.stop()
    assert channel.queue.empty() and not channel.pending
    assert not writes[-1]['buttons'] and not any(writes[-1]['axes'].values())


def test_full_state_keeps_runtime_connection_and_share_fences():
    from test_abertura2_input import InputValidation
    runtime = InputValidation().make_runtime()
    calls = []
    pad = runtime.link.new_pad()
    pad.robust_controls = True
    pad.apply_state = calls.append
    old = runtime.bind_input_channel('session')
    old(state())
    assert calls[-1]['type'] == 'state'
    calls.clear()
    new = runtime.bind_input_channel('session')
    old(state(2))
    assert calls == []
    with pytest.raises(PermissionError, match='Share'):
        new(state(3, ['share']))
    with pytest.raises(ValueError):
        new(state(4, ['ps']))
    assert calls == []


@pytest.mark.asyncio
async def test_short_tap_preserved_and_default_executor_isolated():
    writes = []
    channel = ControlChannel(writes.append, robust_controls=True)
    loop = asyncio.get_running_loop()
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(pool)
    gate = threading.Event()
    blocked = loop.run_in_executor(None, gate.wait)
    channel.start()
    try:
        channel.submit(json.dumps(state(1, ['cross'])))
        channel.submit(json.dumps(state(2)))
        await asyncio.wait_for(channel.queue.join(), .2)
        assert [c['buttons'] for c in writes[:2]] == [['cross'], []]
    finally:
        gate.set()
        await blocked
        await channel.stop()
