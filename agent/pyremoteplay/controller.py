"""Controller methods."""
from __future__ import annotations
import logging
import threading
import sys
import traceback
from typing import Iterable, Union
from collections import deque
from enum import IntEnum, auto
import time
import asyncio

from .stream_packets import FeedbackEvent, FeedbackHeader, ControllerState, StickState
from .errors import RemotePlayError
from .session import Session

_LOGGER = logging.getLogger(__name__)


class Controller:
    """Controller Interface. Sends user input to Remote Play Session."""

    class ButtonAction(IntEnum):
        """Button Action Types."""

        PRESS = auto()
        RELEASE = auto()
        TAP = auto()

    MAX_EVENTS = 5
    STATE_INTERVAL_MAX_MS = 0.200
    STATE_INTERVAL_MIN_MS = 0.100

    @staticmethod
    def buttons() -> list:
        """Return list of valid buttons."""
        return [button.name for button in FeedbackEvent.Type]

    def __init__(self, session=None):
        self._session = session
        self._sequence_event = 0
        self._sequence_state = 0
        self._event_buf = deque([], Controller.MAX_EVENTS)
        self._last_state = ControllerState()
        self._stick_state = ControllerState()

        # LocaPlay BUG-003b: snapshot and serialize state sends across threads.
        self._state_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._event_lock = threading.RLock()
        self.robust_controls = False
        self._event_retries = []
        self._trace_origins = [None] * 4
        self._last_state_at = None
        self.on_state_sent = None  # optional monotonic timestamp observer
        self.last_state_was_keepalive = False  # F0.3: True if last send repeated an unchanged state

        self._should_send = threading.Semaphore()
        self._stop_event = threading.Event()
        self._thread: threading.Thread = None

    def __del__(self):
        self.disconnect()

    def __reset_session(self):
        self._sequence_event = 0
        self._sequence_state = 0
        self._event_buf = deque([], Controller.MAX_EVENTS)
        self._last_state = ControllerState()
        self._stick_state = ControllerState()
        self._trace_origins = [None] * 4
        self._last_state_at = None
        self._event_retries = []

    def __reset_worker(self):
        self._should_send = threading.Semaphore()
        self._stop_event = threading.Event()
        self._thread = None

    def __worker(self):
        """Worker for sending feedback packets. Run in thread."""
        self._should_send.acquire(timeout=1)
        # LocaPlay BUG-0107: o mesmo erro se repetia várias vezes por segundo; registra o primeiro e conta o resto.
        failure, repeated = None, 0
        while self.running:
            try:
                timeout = Controller.STATE_INTERVAL_MAX_MS
                if self.robust_controls and self.ready:
                    with self._event_lock:
                        if self._event_retries:
                            timeout = max(0, min(timeout, self._event_retries[0] - time.monotonic()))
                self._should_send.acquire(timeout=timeout)
                if self.ready:
                    if self.robust_controls:
                        self._retry_events()
                    self.update_sticks()
                    if failure is not None:
                        _LOGGER.info("Controller thread recovered; error repeated %s more times", repeated)
                        failure, repeated = None, 0
            except Exception as error:  # pylint: disable=broad-except
                if str(error) == failure:
                    repeated += 1
                    continue
                failure, repeated = str(error), 0
                _LOGGER.error("Error in controller thread: %s", error)
                if _LOGGER.level == logging.DEBUG:
                    exc_type, exc_value, exc_traceback = sys.exc_info()
                    traceback.print_exception(
                        exc_type, exc_value, exc_traceback, file=sys.stdout
                    )
        self.__reset_worker()
        if repeated:
            _LOGGER.info("Controller thread error repeated %s more times", repeated)
        _LOGGER.info("Controller stopped")

    def connect(self, session: Session):
        """Connect controller to session."""
        if self._session is not None:
            _LOGGER.warning("Controller already connected. Call `disconnect()` first")
            return

        if session is not None:
            if not isinstance(session, Session):
                raise TypeError(f"Expected {Session}. Got {type(session)}")
            if session.is_running:
                raise RemotePlayError("Cannot set a running session")
            if session.is_stopped:
                raise RemotePlayError("Cannot set a stopped session")

        self.__reset_session()
        self.__reset_worker()
        self._session = session

    def start(self):
        """Start Controller.

        This starts the controller worker which listens for when the sticks move
        and sends the state to the host. If this is not called, the
        :meth:`update_sticks() <pyremoteplay.controller.Controller.update_sticks>`
        method needs to be called for the host to receive the state.
        """
        if self._thread is not None:
            _LOGGER.warning("Controller is running. Call `stop()` first")
            return
        if self._session is None:
            _LOGGER.warning("Controller has no session. Call `connect()` first")
            return
        self._thread = threading.Thread(target=self.__worker, daemon=True)
        self._thread.start()

    def stop(self):
        """Stop Controller."""
        self._stop_event.set()
        if self.robust_controls:
            self._should_send.release()

    def disconnect(self):
        """Stop and Disconnect Controller. Must be called to change session."""
        self.stop()
        self.__reset_session()
        self._session = None

    def update_sticks(self, *, force=False):
        """Send controller stick state to host.

        Will be called automatically if controller has been started with
        :meth:`start() <pyremoteplay.controller.Controller.start>`.
        """
        if not self._check_session():
            return False
        with self._send_lock:
            with self._state_lock:
                state = ControllerState(
                    left=(self._stick_state.left.x, self._stick_state.left.y),
                    right=(self._stick_state.right.x, self._stick_state.right.y),
                )
                trace = getattr(self._session.stream, "control_trace", None)
                if trace is not None:
                    origins = tuple(self._trace_origins)
            now = time.monotonic()
            if trace is not None:
                trace.snapshot(self._sequence_state, state, origins)
            if (not force and state == self._last_state and self._last_state_at is not None
                    and now - self._last_state_at < self.STATE_INTERVAL_MAX_MS):
                return True
            keepalive = state == self._last_state
            self._session.stream.send_feedback(
                FeedbackHeader.Type.STATE, self._sequence_state, state=state
            )
            # Commit only a successful send; a failed write must remain retryable.
            self._last_state = state
            self._last_state_at = now
            self._sequence_state = (self._sequence_state + 1) & 0xFFFF
            if self.on_state_sent is not None:
                self.last_state_was_keepalive = keepalive
                self.on_state_sent(time.monotonic())
        return True

    def _require_guest_accepted(self):
        control = getattr(self._session, "ps4_control", None)
        if control is None or not getattr(control, "seat_accepted", False):
            raise RemotePlayError("Segundo assento ainda não foi aceito.")

    def send_seat_state(self, seat, state):
        """Envia um estado adicional usando a sequência comum dos analógicos."""
        if seat != 1 or not isinstance(state, ControllerState):
            raise ValueError("Estado adicional exige assento 1 e ControllerState")
        if not self._check_session():
            return False
        if self._session.type != "PS5":
            raise ValueError("Segundo jogador disponível somente no PS5")
        self._require_guest_accepted()
        with self._send_lock:
            self._require_guest_accepted()
            self._session.stream.send_feedback(
                FeedbackHeader.Type.STATE, self._sequence_state, state=state, seat=seat
            )
            self._sequence_state = (self._sequence_state + 1) & 0xFFFF
        return True

    def send_seat_event(self, seat, button, pressed):
        """Insere o evento do convidado no mesmo histórico do titular."""
        if seat != 1 or not isinstance(button, FeedbackEvent.Type) or type(pressed) is not bool:
            raise ValueError("Evento de assento inválido")
        if button in (FeedbackEvent.Type.PS, FeedbackEvent.Type.SHARE, FeedbackEvent.Type.TOUCHPAD):
            raise ValueError("Botão indisponível para o segundo jogador")
        if not self._check_session():
            return False
        if self._session.type != "PS5":
            raise ValueError("Segundo jogador disponível somente no PS5")
        self._require_guest_accepted()
        with self._event_lock:
            self._require_guest_accepted()
            self._add_event_buffer(FeedbackEvent(button, is_active=pressed, seat=seat))
            if self.robust_controls:
                now = time.monotonic()
                self._event_retries = [now + delay for delay in (.05, .1, .2)]
                self._should_send.release()
            try:
                self._send_event_locked()
            except Exception:
                if pressed:
                    # O envio pode ter chegado: não repetir o press e deixar uma
                    # soltura no histórico para a próxima transmissão confiável.
                    pressed_event = FeedbackEvent(button, is_active=True, seat=seat)
                    pressed_bytes = bytearray(pressed_event.length)
                    pressed_event.pack(pressed_bytes)
                    self._event_buf = deque((record for record in self._event_buf if record != pressed_bytes),
                                            Controller.MAX_EVENTS)
                    self._add_event_buffer(FeedbackEvent(button, is_active=False, seat=seat))
                raise
        return True

    def _send_event(self):
        """Send controller button event."""
        with self._event_lock:
            self._send_event_locked()

    def _send_event_locked(self):
        control = getattr(self._session, "ps4_control", None)
        accepted = bool(control and getattr(control, "seat_accepted", False))
        if not accepted:
            # Um evento antigo do convidado não pode acompanhar o titular após a queda.
            self._event_buf = deque((record for record in self._event_buf if record[0] != 0x81),
                                    Controller.MAX_EVENTS)
        data = b"".join(self._event_buf)
        if not data:
            return
        has_guest = any(record[0] == 0x81 for record in self._event_buf)
        if has_guest:
            self._session.stream.send_feedback(
                FeedbackHeader.Type.EVENT, self._sequence_event, data=data, seat=1
            )
        else:
            self._session.stream.send_feedback(
                FeedbackHeader.Type.EVENT, self._sequence_event, data=data
            )
        self._sequence_event = (self._sequence_event + 1) & 0xFFFF

    def _retry_events(self):
        # Replay the CURRENT history, never an old press after a newer release.
        with self._event_lock:
            if self._event_retries and self._event_retries[0] <= time.monotonic():
                self._event_retries.pop(0)
                self._send_event_locked()

    def _add_event_buffer(self, event: FeedbackEvent):
        """Append event to beginning of byte buffer.
        Oldest event is at the end and is removed
        when buffer is full and a new event is added
        """
        buf = bytearray(event.length)
        event.pack(buf)
        self._event_buf.appendleft(buf)

    def _button(
        self,
        name: Union[str, FeedbackEvent.Type],
        action: Union[str, ButtonAction],
    ) -> tuple[FeedbackEvent.Type, ButtonAction]:
        if not self._check_session():
            return None
        if isinstance(action, self.ButtonAction):
            _action = action
        else:
            try:
                _action = self.ButtonAction[action.upper()]
            except KeyError:
                _LOGGER.error("Invalid Action: %s", action)
                return None
        if isinstance(name, FeedbackEvent.Type):
            button = name
        else:
            try:
                button = FeedbackEvent.Type[name.upper()]
            except KeyError:
                _LOGGER.error("Invalid button: %s", name)
                return None

        with self._event_lock:
            self._add_event_buffer(FeedbackEvent(button, is_active=_action != self.ButtonAction.RELEASE))
            if self.robust_controls:
                now = time.monotonic()
                self._event_retries = [now + delay for delay in (.05, .1, .2)]
                self._should_send.release()
            self._send_event()
        return button, _action

    def button(
        self,
        name: Union[str, FeedbackEvent.Type],
        action: Union[str, ButtonAction] = "tap",
        delay=0.1,
    ):
        """Emulate pressing or releasing button.

        If action is `tap` this method will block by delay.

        :param name: The name of button. Use buttons() to show valid buttons.
        :param action: One of `press`, `release`, `tap`, or `Controller.ButtonAction`.
        :param delay: Delay between press and release. Only used when action is `tap`.
        :return: False when nothing was sent (no ready session or invalid input).
        """
        data = self._button(name, action)
        if not data:
            return False
        button, _action = data
        if _action == self.ButtonAction.TAP:
            time.sleep(delay)
            self.button(button, self.ButtonAction.RELEASE)
        return True

    async def async_button(
        self,
        name: Union[str, FeedbackEvent.Type],
        action: Union[str, ButtonAction] = "tap",
        delay=0.1,
    ):
        """Emulate pressing or releasing button. Async.

        If action is `tap` this coroutine will sleep by delay.

        :param name: The name of button. Use buttons() to show valid buttons.
        :param action: One of `press`, `release`, `tap`, or `Controller.ButtonAction`.
        :param delay: Delay between press and release. Only used when action is `tap`.
        """
        data = self._button(name, action)
        if not data:
            return
        button, _action = data
        if _action == self.ButtonAction.TAP:
            await asyncio.sleep(delay)
            await self.async_button(button, self.ButtonAction.RELEASE)

    def set_sticks(self, left, right):
        """Publish both sticks with one lock and one worker notification."""
        left, right = StickState(*left), StickState(*right)
        with self._state_lock:
            self._stick_state = ControllerState(left=left, right=right)
            trace = getattr(getattr(self._session, 'stream', None), 'control_trace', None)
            if trace is not None:
                self._trace_origins = [(trace.origin_token, getattr(trace.context, 'origin', None), v)
                                      for v in (left.x, left.y, right.x, right.y)]
            self._should_send.release()

    def stick(
        self,
        stick_name: str,
        axis: str = None,
        value: float = None,
        point: Iterable[float, float] = None,
    ):
        """Set Stick State.

        If controller has not been started with
        :meth:`start() <pyremoteplay.controller.Controller.start>`,
        the :meth:`update_sticks() <pyremoteplay.controller.Controller.update_sticks>`
        method needs to be called manually to send stick state.

        The value param represents how far to push the stick away from center.

        The direction mapping is shown below:

        X Axis: Left -1.0, Right 1.0

        Y Axis: Up -1.0, Down 1.0

        Center 0.0

        :param stick_name: The stick to move. One of 'left' or 'right'
        :param axis: The axis to move. One of 'x' or 'y'
        :param value: The value to move stick to. Must be between -1.0 and 1.0
        :param point: An iterable of two floats, which represent coordinates.
            Point takes precedence over axis and value.
            The first value represents the x axis and the second represents the y axis
        """
        with self._state_lock:
            self._set_stick(stick_name, axis, value, point)
            trace = getattr(getattr(self._session, "stream", None), "control_trace", None)
            if trace is not None:
                offset = 0 if stick_name.lower() == "left" else 2
                stick = self._stick_state.left if offset == 0 else self._stick_state.right
                for i, v in enumerate((stick.x, stick.y)):
                    if point is not None or axis.lower() == ("x", "y")[i]:
                        self._trace_origins[offset + i] = (trace.origin_token, getattr(trace.context, "origin", None), v)

    def _set_stick(self, stick_name, axis, value, point):
        """Update under the state lock; network serialization uses a snapshot."""
        stick_name = stick_name.lower()
        if stick_name == "left":
            stick = self._stick_state.left
        elif stick_name == "right":
            stick = self._stick_state.right
        else:
            raise ValueError("Invalid stick: Expected 'left', 'right'")

        if point is not None:
            state = StickState(*point)
            if stick_name == "left":
                self._stick_state.left = state
            else:
                self._stick_state.right = state
            self._should_send.release()
            return

        if axis is None or value is None:
            raise ValueError("Axis and Value can not be None")
        axis = axis.lower()
        values = [stick.x, stick.y]
        if axis == "x":
            values[0] = value
        elif axis == "y":
            values[1] = value
        else:
            raise ValueError("Invalid axis: Expected 'x', 'y'")
        state = StickState(*values)
        if stick_name == "left":
            self._stick_state.left = state
        else:
            self._stick_state.right = state
        self._should_send.release()

    def _check_session(self) -> bool:
        if self.session is None:
            _LOGGER.warning("Controller has no session")
            return False
        if self.session.is_stopped:
            _LOGGER.warning("Session is stopped")
            return False
        if not self.session.is_ready:
            _LOGGER.warning("Session is not ready")
            return False
        return True

    @property
    def stick_state(self) -> ControllerState:
        """Return stick state."""
        return self._stick_state

    @property
    def running(self) -> bool:
        """Return True if running."""
        if not self._session:
            return False
        return not self._session.is_stopped and not self._stop_event.is_set()

    @property
    def ready(self) -> bool:
        """Return True if controller can be used"""
        if not self.session:
            return False
        return self.session.is_ready

    @property
    def session(self) -> Session:
        """Return Session."""
        return self._session
