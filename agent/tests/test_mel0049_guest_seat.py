import asyncio
import threading
from types import SimpleNamespace

import pytest

from consoleagent.guest_seat import GuestSeat, GuestSeatError
from consoleagent.links import GuestInputUncertain, LinkError, PsnLink
from test_mel0049_guest_pad import Controller


class Control:
    platform = 'PS5'
    seat_accepted = False
    def __init__(self):
        self.lost = asyncio.Event()
        self.fail_leave = False
    async def request_guest(self, account, timeout):
        self.seat_accepted = True
    async def wait_guest_loss(self):
        await self.lost.wait()
        self.seat_accepted = False
    async def leave_guest(self, timeout, *, allow_lost=False):
        if self.fail_leave:
            raise TimeoutError()
        self.seat_accepted = False


class Stream:
    def __init__(self):
        self.events = []
    def send_controller_connection(self, seat, connected):
        self.events.append((seat, connected))


def test_open_and_close_neutralize_b_then_primary_and_confirm_leave():
    async def run():
        control, stream, controller, loss = Control(), Stream(), Controller(), []
        seat = GuestSeat(control, stream, controller, lambda *args: loss.append(args), enabled=True)
        pad = await seat.open(bytes(8), bytes([1]) * 8, 1)
        assert stream.events == [(1, True), (0, True)]
        pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
        primary = []
        await seat.close(1, lambda: primary.append('reset'))
        assert primary == ['reset'] and seat.state == 'closed' and not loss
        assert ('button', 1, 'CROSS', False) in controller.events
        assert stream.events[-1] == (1, False)
        with pytest.raises(GuestInputUncertain):
            pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
    asyncio.run(run())


def test_loss_neutralizes_and_notifies_once():
    async def run():
        control, stream, controller, loss = Control(), Stream(), Controller(), []
        notified = asyncio.Event()
        loop = asyncio.get_running_loop()
        def notify(*args):
            loss.append(args)
            loop.call_soon_threadsafe(notified.set)
        seat = GuestSeat(control, stream, controller, notify, enabled=True)
        pad = await seat.open(bytes(8), bytes([1]) * 8, 1)
        pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
        control.lost.set()
        await asyncio.wait_for(notified.wait(), 2)
        assert seat.state == 'lost' and len(loss) == 1 and loss[0][0] == 'seat_lost'
        assert ('button', 1, 'CROSS', False) in controller.events
        with pytest.raises(GuestInputUncertain):
            pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
        with pytest.raises(GuestSeatError):
            await seat.close(1, lambda: None)
    asyncio.run(run())


def test_no_confirmation_never_makes_seat_safe():
    async def run():
        control, stream, loss, notified = Control(), Stream(), [], threading.Event()
        def notify(*args):
            loss.append(args)
            notified.set()
        seat = GuestSeat(control, stream, Controller(), notify, enabled=True)
        await seat.open(bytes(8), bytes([1]) * 8, 1)
        control.fail_leave = True
        with pytest.raises(GuestSeatError):
            await seat.close(.01, lambda: None)
        assert await asyncio.to_thread(notified.wait, 2)
        assert seat.state == 'lost' and loss[0][0] == 'cleanup_failure'
    asyncio.run(run())


def test_recovery_uses_new_control_and_starts_with_full_neutralization():
    async def run():
        first_control, first_controller = Control(), Controller()
        notified = asyncio.Event()
        loop = asyncio.get_running_loop()
        first = GuestSeat(first_control, Stream(), first_controller,
                          lambda *_: loop.call_soon_threadsafe(notified.set), enabled=True)
        old_pad = await first.open(bytes(8), bytes([1]) * 8, 1)
        old_pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
        first_control.lost.set()
        await asyncio.wait_for(notified.wait(), 2)
        second_controller = Controller()
        second = GuestSeat(Control(), Stream(), second_controller, lambda *_: None, enabled=True)
        new_pad = await second.open(bytes(8), bytes([1]) * 8, 1)
        assert ('button', 1, 'CROSS', False) in second_controller.events
        assert second_controller.events[-1] == ('axes', 1, 0, 0, 0, 0)
        with pytest.raises(GuestInputUncertain):
            old_pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
        new_pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
        await second.close(1, lambda: None)
    asyncio.run(run())


def test_second_seat_is_off_by_default_and_rejects_same_account():
    with pytest.raises(GuestSeatError):
        GuestSeat(Control(), Stream(), Controller(), lambda *_: None)
    async def run():
        seat = GuestSeat(Control(), Stream(), Controller(), lambda *_: None, enabled=True)
        with pytest.raises(GuestSeatError):
            await seat.open(bytes(8), bytes(8), 1)
    asyncio.run(run())


def test_prepare_timeout_never_opens_seat_or_accepts_late_input():
    class SlowControl(Control):
        async def request_guest(self, account, timeout):
            await asyncio.Event().wait()
    async def run():
        loss = []
        seat = GuestSeat(SlowControl(), Stream(), Controller(), lambda *args: loss.append(args), enabled=True)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(seat.open(bytes(8), bytes([1]) * 8, 1), .05)
        assert seat.state == 'lost' and seat.pad is None
        assert loss and loss[0][0] == 'prepare_failure'
    asyncio.run(run())


def test_psn_link_guest_open_and_ordered_close_require_gate(monkeypatch):
    link = PsnLink(multiplayer_guest_enabled=True)
    with pytest.raises(LinkError):
        link.prepare_guest(bytes(8), bytes([1]) * 8, lambda *_: None)
    control, stream, controller = Control(), Stream(), Controller()
    primary = []
    link._session = SimpleNamespace(type='PS5', ps4_control=control, stream=stream)
    link._controller = controller
    link._primary_pad = SimpleNamespace(robust_controls=False, reset_strict=lambda: primary.append('reset'))
    signals = []
    link._multiplayer_gate = SimpleNamespace(signal=lambda op, clean=False: signals.append((op, clean)))
    link._multiplayer_gate_active = True
    monkeypatch.setattr(link, '_stop_without_gate', lambda: None)
    try:
        pad = link.prepare_guest(bytes(8), bytes([1]) * 8, lambda *_: None)
        pad.apply({'type': 'button', 'name': 'cross', 'pressed': True})
        link.stop()
        assert primary == ['reset']
        assert stream.events == [(1, True), (0, True), (1, False)]
        assert ('button', 1, 'CROSS', False) in controller.events
        assert signals == [('guest_begin', False), ('closed', True)]
    finally:
        link._stop_loop()


def test_psn_link_lost_guest_retains_gate(monkeypatch):
    link = PsnLink(multiplayer_guest_enabled=True)
    control, stream, controller = Control(), Stream(), Controller()
    link._session = SimpleNamespace(type='PS5', ps4_control=control, stream=stream)
    link._controller = controller
    link._primary_pad = SimpleNamespace(robust_controls=False, reset_strict=lambda: None)
    signals, lost = [], threading.Event()
    link._multiplayer_gate = SimpleNamespace(signal=lambda op, clean=False: signals.append((op, clean)))
    link._multiplayer_gate_active = True
    monkeypatch.setattr(link, '_stop_without_gate', lambda: None)
    try:
        link.prepare_guest(bytes(8), bytes([1]) * 8, lambda *_: lost.set())
        link._loop.call_soon_threadsafe(control.lost.set)
        assert lost.wait(3)
        with pytest.raises(LinkError, match='console retido'):
            link.stop()
        assert signals == [('guest_begin', False), ('closed', False)]
    finally:
        link._stop_loop()


def test_one_recovery_after_partial_input_and_confirmed_departure(monkeypatch):
    link = PsnLink(multiplayer_guest_enabled=True)
    control, stream, controller = Control(), Stream(), Controller()
    link._session = SimpleNamespace(type='PS5', ps4_control=control, stream=stream)
    link._controller = controller
    link._primary_pad = SimpleNamespace(robust_controls=False, reset_strict=lambda: None)
    signals, lost = [], threading.Event()
    link._multiplayer_gate = SimpleNamespace(signal=lambda op, clean=False: signals.append((op, clean)))
    link._multiplayer_gate_active = True
    monkeypatch.setattr(link, '_stop_without_gate', lambda: None)
    try:
        old = link.prepare_guest(bytes(8), bytes([1]) * 8, lambda *_: lost.set())
        controller.fail_press = True
        with pytest.raises(GuestInputUncertain):
            old.apply({'type': 'button', 'name': 'cross', 'pressed': True})
        assert lost.wait(3)
        controller.fail_press = False
        new = link.recover_guest(bytes(8), bytes([1]) * 8, lambda *_: None)
        assert new is not old and link._guest.state == 'active'
        assert stream.events == [(1, True), (0, True), (1, False), (1, True), (0, True)]
        with pytest.raises(LinkError):
            link.recover_guest(bytes(8), bytes([1]) * 8, lambda *_: None)
        link.stop()
    finally:
        link._stop_loop()


def test_recovery_rejects_unconfirmed_departure(monkeypatch):
    link = PsnLink(multiplayer_guest_enabled=True)
    control, stream, controller, lost = Control(), Stream(), Controller(), threading.Event()
    link._session = SimpleNamespace(type='PS5', ps4_control=control, stream=stream)
    link._controller = controller
    link._primary_pad = SimpleNamespace(robust_controls=False, reset_strict=lambda: None)
    signals = []
    link._multiplayer_gate = SimpleNamespace(signal=lambda op, clean=False: signals.append((op, clean)))
    link._multiplayer_gate_active = True
    try:
        old = link.prepare_guest(bytes(8), bytes([1]) * 8, lambda *_: lost.set())
        controller.fail_press = True
        with pytest.raises(GuestInputUncertain):
            old.apply({'type': 'button', 'name': 'cross', 'pressed': True})
        assert lost.wait(3)
        control.fail_leave = True
        with pytest.raises(LinkError):
            link.recover_guest(bytes(8), bytes([1]) * 8, lambda *_: None)
        assert signals[-1] == ('closed', False)
        assert stream.events == [(1, True), (0, True)]
    finally:
        link._stop_loop()


def test_dropped_seat_recovers_only_after_explicit_leave_ack(monkeypatch):
    class DroppedControl(Control):
        async def wait_guest_loss(self):
            await self.lost.wait()
            self.seat_accepted = False
            return 'seat_dropped'
        async def leave_guest(self, timeout, *, allow_lost=False):
            if not self.seat_accepted:
                assert allow_lost is True
            if self.fail_leave:
                raise TimeoutError()
            self.seat_accepted = False
    link = PsnLink(multiplayer_guest_enabled=True)
    control, stream, controller, lost = DroppedControl(), Stream(), Controller(), threading.Event()
    link._session = SimpleNamespace(type='PS5', ps4_control=control, stream=stream)
    link._controller = controller
    link._primary_pad = SimpleNamespace(robust_controls=False, reset_strict=lambda: None)
    link._multiplayer_gate = SimpleNamespace(signal=lambda *args, **kwargs: None)
    link._multiplayer_gate_active = True
    try:
        old = link.prepare_guest(bytes(8), bytes([1]) * 8, lambda *_: lost.set())
        link._loop.call_soon_threadsafe(control.lost.set)
        assert lost.wait(3)
        control.lost = asyncio.Event()
        new = link.recover_guest(bytes(8), bytes([1]) * 8, lambda *_: None)
        assert new is not old and link._guest.state == 'active'
        assert stream.events == [(1, True), (0, True), (1, False), (1, True), (0, True)]
        # Nenhuma entrada do pad da geração antiga volta após a recuperação.
        with pytest.raises(GuestInputUncertain):
            old.apply({'type': 'button', 'name': 'cross', 'pressed': True})
        link._run(link._guest.close(1, lambda: None), 3)
    finally:
        link._stop_loop()
