"""Regressões do feedback real, sem console nem tráfego de rede."""
from types import SimpleNamespace
from unittest.mock import Mock
import threading

import pytest

from pyremoteplay.controller import Controller
from pyremoteplay.stream_packets import StickState


@pytest.fixture
def pad(monkeypatch):
    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr('pyremoteplay.controller.time', SimpleNamespace(monotonic=lambda: clock.now))
    stream = SimpleNamespace(send_feedback=Mock())
    controller = Controller(SimpleNamespace(is_ready=True, is_stopped=False, stream=stream))
    return controller, stream.send_feedback, clock


def test_lost_udp_state_recovers_while_stick_is_held(pad):
    controller, send, clock = pad
    delivered = []
    def network(kind, seq, *, state):
        if seq:  # primeiro datagrama perdido
            delivered.append((state.right.x, state.right.y))
    send.side_effect = network
    controller.stick('right', point=(.75, -.5))
    controller.update_sticks()
    clock.now += .201
    controller.update_sticks()
    assert delivered == [(StickState(.75, -.5).x, StickState(.75, -.5).y)]
    assert send.call_args.args[1] == 1


def test_feedback_uses_snapshot_instead_of_live_state(pad):
    controller, send, _ = pad
    delivered = []
    controller.stick('right', point=(.5, -.5))
    def serialize(kind, seq, *, state):
        x = state.right.x
        controller.stick('right', point=(-.75, .75))
        delivered.append((x, state.right.y))
    send.side_effect = serialize
    controller.update_sticks()
    expected = StickState(.5, -.5)
    assert delivered == [(expected.x, expected.y)]


def test_failed_send_retries_same_state(pad):
    controller, send, clock = pad
    controller.stick('right', point=(.5, .5))
    send.side_effect = OSError('datagram failed')
    with pytest.raises(OSError):
        controller.update_sticks()
    send.side_effect = None
    clock.now += .01
    controller.update_sticks()
    assert send.call_count == 2


def test_held_state_has_no_duplicate_before_keepalive(pad):
    controller, send, clock = pad
    controller.stick('right', point=(.5, .5))
    controller.update_sticks()
    clock.now += .1
    controller.update_sticks()
    assert send.call_count == 1


def test_worker_resends_held_stick_without_more_input():
    repeated = threading.Event()
    sent = []
    def network(kind, seq, *, state):
        sent.append((seq, state.right.x))
        if len(sent) >= 2:
            repeated.set()
    controller = Controller(SimpleNamespace(is_ready=True, is_stopped=False,
        stream=SimpleNamespace(send_feedback=network)))
    controller.stick('right', point=(.75, 0.0))
    controller.start()
    worker = controller._thread
    try:
        assert repeated.wait(1), 'worker deve reenviar sem novo movimento'
        assert sent[:2] == [(0, StickState(.75, 0).x), (1, StickState(.75, 0).x)]
    finally:
        controller.stop()
        worker.join(1)
        assert not worker.is_alive()


def test_concurrent_updates_serialize_sends_and_preserve_next_change():
    entered, finish = threading.Event(), threading.Event()
    sent = []
    def network(kind, seq, *, state):
        if seq == 0:
            entered.set()
            assert finish.wait(1)
        sent.append((seq, state.right.x))
    controller = Controller(SimpleNamespace(is_ready=True, is_stopped=False,
        stream=SimpleNamespace(send_feedback=network)))
    controller.stick('right', point=(.5, 0.0))
    first = threading.Thread(target=controller.update_sticks)
    second = threading.Thread(target=controller.update_sticks)
    first.start()
    try:
        assert entered.wait(1)
        # Escrita não espera pelo envio; o próximo envio deve enxergar a mudança.
        controller.stick('right', point=(-.5, 0.0))
        second.start()
    finally:
        finish.set()
        first.join(1)
        if second.ident is not None:
            second.join(1)
    assert sent == [(0, StickState(.5, 0).x), (1, StickState(-.5, 0).x)]


@pytest.mark.parametrize('robust_controls', [False, True])
def test_direct_pad_measures_actual_sends_not_axis_calls(pad, robust_controls):
    from consoleagent.links import DirectPad
    controller, send, clock = pad
    direct = DirectPad(controller, robust_controls=robust_controls)
    for value in [.1, .3, .5]:
        direct.apply({'type': 'axis', 'name': 'right_x', 'value': value})
    controller.update_sticks()
    assert not direct.send_timing.samples
    clock.now += .201
    controller.update_sticks()
    clock.now += .201
    controller.update_sticks()
    assert send.call_count == 3
    # F0.3: o reenvio do mesmo estado é keepalive e não conta como taxa real de envio.
    assert not direct.send_timing.samples
    assert list(direct.keepalive_timing.samples) == pytest.approx([201])
    # F0b: 452 ms entre estados novos excede 100 ms: registrar pausa, não cadência ativa.
    clock.now += .05
    direct.apply({'type': 'axis', 'name': 'right_x', 'value': .9})
    controller.update_sticks()
    assert send.call_count == 4
    assert not direct.send_timing.samples
    assert list(direct.idle_timing.samples) == pytest.approx([452])
    # Um novo estado 10 ms depois comprova cadência ativa, sem misturar a pausa.
    clock.now += .01
    direct.apply({'type': 'axis', 'name': 'right_x', 'value': .8})
    controller.update_sticks()
    assert send.call_count == 5
    assert list(direct.send_timing.samples) == pytest.approx([10])
    assert list(direct.idle_timing.samples) == pytest.approx([452])
    assert list(direct.keepalive_timing.samples) == pytest.approx([201])
