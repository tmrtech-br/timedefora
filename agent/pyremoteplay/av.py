"""AV for pyremoteplay."""
from __future__ import annotations
import logging
import os
import time
from collections import deque
from typing import TYPE_CHECKING, Callable

from .stream_packets import AVPacket, Packet
from .const import FFMPEG_PADDING

if TYPE_CHECKING:
    from .session import Session
    from pyremoteplay.receiver import AVReceiver

_LOGGER = logging.getLogger(__name__)
# Mesmo logger dos demais resumos de mídia, para a linha chegar ao registro do agente.
_METRICS = logging.getLogger("consoleagent.media_telemetry")


class QueueEvidence:
    """Só observa a fila de pacotes antes de decodificar (CONTROL_TRACE_ENABLED=true)."""

    WINDOW = 10

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.start = clock()
        self.packets = self.depth_max = 0
        self.wait_total = self.wait_max = 0.0

    def record(self, queued_at, depth):
        now = self.clock()
        wait = 0.0 if queued_at is None else max(0.0, now - queued_at) * 1000
        self.packets += 1
        self.depth_max = max(self.depth_max, depth)
        self.wait_total += wait
        self.wait_max = max(self.wait_max, wait)
        if now - self.start >= self.WINDOW:
            _METRICS.info(
                "av_queue_metrics pacotes=%d fila_max=%d espera_media_ms=%.1f espera_max_ms=%.1f",
                self.packets, self.depth_max, self.wait_total / self.packets, self.wait_max,
            )
            self.__init__(self.clock)


class AVHandler:
    """AV Handler."""

    def __del__(self):
        self._queue.clear()

    def __init__(self, session: Session):
        self._session = session
        self._receiver = None
        self._v_stream = None
        self._a_stream = None
        self._cipher = None
        self._queue = deque(maxlen=5000)
        self._worker = None
        self._evidence = (QueueEvidence() if os.environ.get("CONTROL_TRACE_ENABLED", "false").lower() == "true"
                          else None)
        self._queued_at = deque()
        self._last_congestion = 0
        self._waiting = False

    def add_receiver(self, receiver: AVReceiver):
        """Add AV reciever and run."""
        if self._receiver:
            raise RuntimeError("Cannot add Receiver more than once")
        if receiver is not None:
            self._receiver = receiver
            # pylint: disable=protected-access
            self._receiver._set_session(self._session)
            self._receiver._get_video_codec()

    def set_cipher(self, cipher):
        """Set cipher. Schedules handler to run."""
        self._cipher = cipher
        self._session.events.emit("av_ready")

    def set_headers(self, v_header: bytes, a_header: bytes):
        """Set headers."""
        if self._receiver:
            self._v_stream = AVStream(
                "video",
                v_header,
                self._receiver.handle_video_data,
                self._send_video_corrupt,
                diagnostics=getattr(self._receiver, 'video_diagnostics', None),
            )
            self._a_stream = AVStream(
                "audio",
                a_header,
                self._receiver.handle_audio_data,
                self._send_corrupt,
            )
            # pylint: disable=protected-access
            self._receiver._get_audio_codec(a_header)
            # self._schedule_congestion()

    def add_packet(self, msg: bytes):
        """Add Packet."""
        packet = Packet.parse(msg, {"host_type": self._session.type})
        if len(self._queue) >= self._queue.maxlen:
            self._queue.clear()
            self._waiting = True
            _LOGGER.warning("AV Handler max queue size exceeded")
            self._session.error = (
                "Decoder could not keep up. Try lowering framerate / resolution"
            )
            self._session.stop()
            return
        if self._waiting and packet.unit_index == 0:
            self._waiting = False
        if not self._waiting:
            if self._evidence is not None:
                self._queued_at.append(time.monotonic())
            self._queue.append(packet)

    def process_packet(self):
        """Process AV Packet."""
        try:
            packet = self._queue.popleft()
        except IndexError:
            time.sleep(0.0001)
            return
        if self._evidence is not None:
            queued_at = self._queued_at.popleft() if self._queued_at else None
            self._evidence.record(queued_at, len(self._queue) + 1)
        packet.decrypt(self._cipher)
        self._handle(packet)

    def worker(self):
        """Worker for AV Handler. Run in thread."""
        while not self._session.is_stopped:
            self.process_packet()
        _LOGGER.debug("Closing AV Receiver")
        self._receiver.close()
        self._queue.clear()
        _LOGGER.debug("AV Receiver Closed")

    def _handle(self, packet: AVPacket):
        # _LOGGER.debug(packet)
        if not self._receiver:
            return
        if packet.type == AVPacket.Type.VIDEO:
            stream = self._v_stream
        else:
            stream = self._a_stream
        stream.handle(packet)

    def _schedule_congestion(self):
        self._session.loop.call_later(0.5, self._send_congestion)

    def _send_congestion(self):
        # TODO: Use or don't use?
        now = time.time()
        if now - self._last_congestion > 0.2 and not self._session.is_stopped:
            self._session._sync_run_io(  # pylint: disable=protected-access
                self._session.stream.send_congestion, self.received, self.lost
            )
            self._v_stream.reset_counters()
            self._a_stream.reset_counters()
            self._last_congestion = now
            self._schedule_congestion()

    def _send_video_corrupt(self, last_complete: int, current: int):
        notify = getattr(self._receiver, 'video_discontinuity', None)
        if notify is not None:
            notify()
        self._send_corrupt(last_complete, current)

    def _send_corrupt(self, last_complete: int, current: int):
        """Handle corrupt frame.

        :param last_complete: The last frame index that was completed
        :param current: The current frame index
        """
        # current -= 1 # Could be wrong
        if not self._session.is_stopped:
            self._session.stream.send_corrupt(last_complete, current)

    @property
    def has_receiver(self) -> bool:
        """Return True if receiver is not None."""
        return self._receiver is not None

    @property
    def lost(self) -> int:
        """Return Total AV packets lost."""
        return self._v_stream.lost + self._a_stream.lost

    @property
    def received(self) -> int:
        """Return Total AV packets received."""
        return self._v_stream.received + self._a_stream.received


class AVStream:
    """AV Stream."""

    TYPE_VIDEO = "video"
    TYPE_AUDIO = "audio"

    def __init__(
        self,
        av_type: str,
        header: bytes,
        callback_done: Callable[[bytes], None],
        callback_corrupt: Callable[[int, int], None],
        *, diagnostics=None,
    ):
        self._diagnostics = diagnostics if av_type == self.TYPE_VIDEO else None
        self._type = av_type
        self._callback_done = callback_done
        self._callback_corrupt = callback_corrupt
        self._header = header
        self._packets = []
        self._frame = -1
        self._last_unit = -1
        self._lost = 0
        self._received = 0
        self._last_index = -1
        self._frame_bad_order = False
        self._last_complete = 0
        self._missing = []
        self._pending_frames = {}
        self._flushed_frame = None

        if self._type not in [AVStream.TYPE_VIDEO, AVStream.TYPE_AUDIO]:
            raise ValueError("Invalid Type")
        if av_type == AVStream.TYPE_VIDEO:
            self._header = b"".join([self._header, bytes(FFMPEG_PADDING)])

    def reset_counters(self):
        """Reset packet counters."""
        self._lost = self._received = 0

    def _set_new_frame(self, packet: AVPacket):
        self._frame_bad_order = False
        self._missing = []
        self._packets = []
        self._frame = packet.frame_index
        self._last_unit = -1
        # _LOGGER.debug("Started New Frame: %s", self.frame)

    def _handle_missing_packet(self, index: int, unit_index: int):
        """Mark missing unit indexes as missing. Write null placeholder bytes for each."""
        if not self._frame_bad_order:
            _LOGGER.warning(
                "Received unit out of order: %s, expected: %s",
                unit_index,
                self.last_unit + 1,
            )
            self._frame_bad_order = True

        _range = range(self.last_unit + 1, unit_index)
        for _ in _range:
            self._packets.append(b"")
        self._missing.extend(range(self.last_unit + 1, unit_index))
        if self._lost > 65535:
            self._lost = 0
        self._lost += index - self._last_index - 1
        if self._lost > 65535:
            self._lost = 1
        self._last_unit = unit_index - 1

    def _handle_src_packet(self, packet: AVPacket):
        if packet.is_last_src and not self._frame_bad_order:
            if len(self._packets) < packet.frame_length_src:
                _LOGGER.error("Frame buffer missing packets")
                return
            self._last_complete = packet.frame_index
            if self._diagnostics is not None:
                self._diagnostic_au_complete = True

            if self._type == AVStream.TYPE_AUDIO:
                self._callback_done(b"".join(self._packets[: packet.frame_length_src]))
            else:
                # First two decrypted bytes is the difference of the unit size and the data size.
                self._callback_done(
                    self._header
                    + b"".join(
                        [
                            packet[2:]
                            for packet in self._packets[: packet.frame_length_src]
                        ]
                    )
                )

    def _handle_fec_packet(self, packet: AVPacket):
        try:
            import pyjerasure  # pylint: disable=import-outside-toplevel
        except ModuleNotFoundError:
            return
        if not self._frame_bad_order and not self._missing:
            # Ignore FEC packets if all src packets received.
            return
        if packet.is_last:
            if len(self._missing) <= packet.frame_length_fec:
                if self._diagnostics is not None:
                    self._diagnostics.fec('attempts')
                matrix = pyjerasure.Matrix(
                    "cauchy", packet.frame_length_src, packet.frame_length_fec, 8
                )
                restored = b""
                packets = self._packets
                max_size = max([len(packet) for packet in packets])
                size = pyjerasure.align_size(matrix, max_size)
                missing = tuple(self._missing)
                buf = b"".join([packet.ljust(size, b"\x00") for packet in packets])
                _LOGGER.debug("Attempting FEC Decode")
                try:
                    restored = pyjerasure.decode_from_bytes(
                        matrix,
                        buf,
                        missing,
                        size,
                    )
                except Exception as err:  # pylint: disable=broad-except
                    _LOGGER.error(err)
                    if self._diagnostics is not None:
                        self._diagnostics.fec('failed')
                    return
                if restored:
                    if self._diagnostics is not None:
                        self._diagnostics.fec('recovered')
                        self._diagnostic_au_complete = True
                    self._last_complete = packet.frame_index
                    _LOGGER.debug("FEC Successful")
                    for index in missing:
                        packets[index] = restored[
                            size * index : size * (index + 1)
                        ].rstrip(b"\x00")

                    if self._type == AVStream.TYPE_AUDIO:
                        self._callback_done(
                            b"".join(packets[: packet.frame_length_src])
                        )
                    else:
                        self._callback_done(
                            self._header
                            + b"".join(
                                [
                                    packet[2:]
                                    for packet in packets[: packet.frame_length_src]
                                ]
                            )
                        )
                else:
                    _LOGGER.warning("FEC Failed")
                    if self._diagnostics is not None:
                        self._diagnostics.fec('failed')

    def handle(self, packet: AVPacket):
        """Assemble out-of-order UDP units before feeding the frame decoder."""
        index = packet.frame_index
        if self._flushed_frame is not None:
            advance = (index - self._flushed_frame) & 0xffff
            if not 0 < advance < 0x8000:
                return
        if not 0 <= packet.unit_index < packet.frame_length <= 2048:
            return
        self._pending_frames.setdefault(index, {}).setdefault(packet.unit_index, packet)
        while self._pending_frames:
            oldest = min(self._pending_frames, key=lambda frame: (frame - index + 0x8000) & 0xffff)
            units = self._pending_frames[oldest]
            sample = next(iter(units.values()))
            source = sample.frame_length_src
            complete = 0 < source <= sample.frame_length and all(unit in units for unit in range(source))
            newest_delta = max((frame - oldest) & 0xffff for frame in self._pending_frames)
            if not complete and newest_delta < 2 and len(units) < sample.frame_length:
                break
            self._pending_frames.pop(oldest)
            self._flushed_frame = oldest
            if self._diagnostics is not None:
                self._diagnostic_au_complete = False
            for unit, fragment in sorted(units.items()):
                if not complete or unit < source:
                    self._handle_ordered(fragment)
            if self._diagnostics is not None:
                self._diagnostics.au(self._diagnostic_au_complete)

    def _handle_ordered(self, packet: AVPacket):
        if self._received > 65535:
            self._received = 0
        self._received += 1
        if self._received > 65535:
            self._received = 1

        # New Video Frame.
        if packet.frame_index != self.frame:
            next_expected = (self._last_complete + 1) & 0xffff
            if next_expected != packet.frame_index:
                self._callback_corrupt(next_expected, packet.frame_index)
            self._set_new_frame(packet)

        # Check if packet is in order
        if packet.unit_index != self.last_unit + 1:
            self._handle_missing_packet(packet.index, packet.unit_index)

        self._last_unit += 1
        if self._type == AVStream.TYPE_AUDIO:
            self._packets.append(packet.data[: packet.frame_size_audio])
        else:
            self._packets.append(packet.data)

        # Current Frame is src.
        if not packet.is_fec:
            self._handle_src_packet(packet)
        else:
            self._handle_fec_packet(packet)

    @property
    def frame(self) -> int:
        """Return Current Frame Index."""
        return self._frame

    @property
    def last_unit(self) -> int:
        """Return last unit."""
        return self._last_unit

    @property
    def lost(self) -> int:
        """Return Total AV packets lost."""
        return self._lost

    @property
    def received(self) -> int:
        """Return Total AV packets received."""
        return self._received
