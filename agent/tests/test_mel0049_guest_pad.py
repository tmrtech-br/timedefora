import threading
from types import SimpleNamespace

import pytest

from consoleagent.links import DirectPad, GuestPad, GuestInputUncertain


class Controller:
    def __init__(self):
        self.events = []
        self.fail_press = False
        self.fail_release = False
        self.fail_state = False

    def send_seat_event(self, seat, button, pressed):
        self.events.append(('button', seat, button.name, pressed))
        if pressed and self.fail_press or not pressed and self.fail_release:
            raise OSError('envio incerto')
        return True

    def send_seat_state(self, seat, state):
        self.events.append(('axes', seat, state.left.x, state.left.y, state.right.x, state.right.y))
        if self.fail_state:
            raise OSError('envio incerto')
        return True


def test_partial_press_is_retained_and_new_input_is_blocked():
    controller = Controller()
    pad = GuestPad(controller)
    controller.fail_press = True
    with pytest.raises(GuestInputUncertain):
        pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
    with pytest.raises(GuestInputUncertain):
        pad.apply({'type': 'button', 'name': 'circle', 'pressed': True})
    controller.fail_press = False
    pad.neutralize()
    assert ('button', 1, 'CROSS', False) in controller.events
    assert controller.events[-1] == ('axes', 1, 0, 0, 0, 0)


def test_neutralization_attempts_all_and_keeps_failure_blocked():
    controller = Controller()
    pad = GuestPad(controller)
    pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
    pad.apply({'type': 'button', 'name': 'circle', 'pressed': True})
    controller.fail_release = True
    with pytest.raises(GuestInputUncertain):
        pad.neutralize()
    assert ('button', 1, 'CROSS', False) in controller.events
    assert ('button', 1, 'CIRCLE', False) in controller.events
    assert controller.events[-1] == ('axes', 1, 0, 0, 0, 0)
    with pytest.raises(GuestInputUncertain):
        pad.apply({'type': 'axis', 'name': 'left_x', 'value': 1})


def test_failed_release_is_retried_even_without_local_press():
    controller = Controller()
    pad = GuestPad(controller)
    controller.fail_release = True
    with pytest.raises(GuestInputUncertain):
        pad.apply({'type': 'button', 'name': 'cross', 'pressed': False})
    controller.fail_release = False
    pad.neutralize()
    assert controller.events.count(('button', 1, 'CROSS', False)) == 2


def test_neutralize_serializes_with_inflight_press():
    controller = Controller()
    entered, release = threading.Event(), threading.Event()
    original = controller.send_seat_event
    def send(seat, button, pressed):
        if pressed:
            entered.set()
            assert release.wait(3)
        return original(seat, button, pressed)
    controller.send_seat_event = send
    pad = GuestPad(controller)
    first = threading.Thread(target=lambda: pad.apply({'type': 'button', 'name': 'cross', 'pressed': True}))
    second = threading.Thread(target=pad.neutralize)
    first.start()
    assert entered.wait(3)
    second.start()
    release.set()
    first.join(3)
    second.join(3)
    assert not first.is_alive() and not second.is_alive()
    assert controller.events[0] == ('button', 1, 'CROSS', True)
    assert controller.events[1] == ('button', 1, 'CROSS', False)
    with pytest.raises(GuestInputUncertain):
        pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})


def test_primary_strict_neutral_is_sent_after_uncertain_axis_write():
    from pyremoteplay.controller import Controller as RealController
    sent = []
    def send(*args, **kwargs):
        state = kwargs['state']
        sent.append((state.left.x, state.left.y))
        if len(sent) == 2:
            raise OSError('pode ter chegado')
    stream = SimpleNamespace(send_feedback=send, control_trace=None)
    session = SimpleNamespace(stream=stream, is_stopped=False, is_ready=True, type='PS5')
    controller = RealController(session)
    controller.update_sticks()
    controller.set_sticks((1.0, 0.0), (0.0, 0.0))
    with pytest.raises(OSError):
        controller.update_sticks()
    pad = DirectPad(controller)
    pad.reset_strict()
    assert sent == [(0, 0), (32767, 0), (0, 0)]
