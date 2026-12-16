"""AV for pyremoteplay."""
from __future__ import annotations
import logging
import os
import time
import threading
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
        self._congestion_enabled = False
        self._congestion_started = False
        self._congestion_stopped = False
        self._congestion_bad_windows = 0
        self._congestion_totals = dict(congestion_sent_n=0, congestion_received_sum=0,
                                       congestion_lost_sum=0)
        self._congestion_lock = threading.Lock()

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
            enabled = (getattr(self._receiver, 'ps5_congestion_feedback', False) is True
                       and getattr(self._session, 'type', None) == 'PS5')
            self._v_stream = AVStream(
                "video",
                v_header,
                self._receiver.handle_video_data,
                self._send_video_corrupt,
                diagnostics=getattr(self._receiver, 'video_diagnostics', None),
                fec_enabled=getattr(self._receiver, 'fec_enabled', True),
                callback_loss=getattr(self._receiver, 'video_loss', None),
                congestion_feedback=enabled,
            )
            self._a_stream = AVStream(
                "audio",
                a_header,
                self._receiver.handle_audio_data,
                self._send_corrupt,
                congestion_feedback=enabled,
            )
            # pylint: disable=protected-access
            self._receiver._get_audio_codec(a_header)
            if not self._congestion_started:
                self._congestion_started = True
                self._congestion_enabled = (
                    getattr(self._receiver, 'ps5_congestion_feedback', False) is True
                    and getattr(self._session, 'type', None) == 'PS5')
                _METRICS.info('ps5_congestion aplicado=%s', str(self._congestion_enabled).lower())
                if self._congestion_enabled:
                    self._last_congestion = time.monotonic()
                    self._schedule_congestion()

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
        if self._congestion_enabled and not self._congestion_stopped and not self._session.is_stopped:
            delay = max(0., self._last_congestion + .2 - time.monotonic())
            self._session.loop.call_later(delay, self._send_congestion)

    def _send_congestion(self):
        if not self._congestion_enabled or self._congestion_stopped or self._session.is_stopped:
            return
        received, lost = 0, 0
        for stream in (self._v_stream, self._a_stream):
            r, l = stream.take_counters()
            received += r
            lost += l
        self._congestion_bad_windows = (self._congestion_bad_windows + 1
            if lost > received * .05 else 0)
        if self._congestion_bad_windows >= 3:
            self._stop_congestion('perda')
            return
        received, lost = min(65535, received), min(65535, lost)
        self._last_congestion = time.monotonic()
        try:
            pending = self._session._sync_run_io(  # pylint: disable=protected-access
                self._write_congestion, received, lost
            )
            if pending is not None:
                pending.add_done_callback(self._congestion_done)
        except Exception:  # Scheduler/executor failure must also latch the switch.
            self._stop_congestion('erro_envio')

    def _congestion_done(self, pending):
        if pending.cancelled() or pending.exception() is not None:
            self._stop_congestion('erro_envio')

    def _write_congestion(self, received, lost):
        try:
            if self._session.is_stopped or self._congestion_stopped:
                return
            self._session.stream.send_congestion(received, lost)
            with self._congestion_lock:
                self._congestion_totals['congestion_sent_n'] += 1
                self._congestion_totals['congestion_received_sum'] += received
                self._congestion_totals['congestion_lost_sum'] += lost
            # Only schedule after completion: no overlapping sends or stale work.
            if not self._session.is_stopped and not self._congestion_stopped:
                self._session.loop.call_soon_threadsafe(self._schedule_congestion)
        except Exception:  # Do not expose transport exception contents or secrets.
            self._stop_congestion('erro_envio')

    def _stop_congestion(self, reason):
        if not self._congestion_stopped:
            self._congestion_stopped = True
            _METRICS.info('congestion_parado motivo=%s', reason)

    @property
    def congestion_counters(self):
        with self._congestion_lock:
            return dict(self._congestion_totals)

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
        *, diagnostics=None, fec_enabled=True, callback_loss=None, congestion_feedback=False,
    ):
        self._diagnostics = diagnostics if av_type == self.TYPE_VIDEO else None
        self._type = av_type
        self._callback_done = callback_done
        self._callback_loss = callback_loss
        self._callback_corrupt = callback_corrupt
        self._header = header
        self._packets = []
        self._frame = -1
        self._last_unit = -1
        self._lost = 0
        self._received = 0
        self._congestion_feedback = congestion_feedback is True
        self._counter_lock = threading.Lock() if self._congestion_feedback else None
        self._last_index = -1
        self._frame_bad_order = False
        self._last_complete = 0
        self._missing = []
        self._pending_frames = {}
        self._flushed_frame = None
        self._fec_enabled = fec_enabled is True
        self._fec_decode = None
        self._fec_counters = dict(attempts=0, recovered=0, failed=0, insufficient_parity=0)
        if av_type == self.TYPE_VIDEO:
            if self._fec_enabled:
                try:
                    from .fec import decode
                    self._fec_decode = decode
                except ImportError:
                    _LOGGER.warning("FEC unavailable; video recovery disabled")
            else:
                _LOGGER.warning("FEC disabled by configuration")

        if self._type not in [AVStream.TYPE_VIDEO, AVStream.TYPE_AUDIO]:
            raise ValueError("Invalid Type")
        if av_type == AVStream.TYPE_VIDEO:
            self._header = b"".join([self._header, bytes(FFMPEG_PADDING)])

    def reset_counters(self):
        """Reset packet counters."""
        if self._congestion_feedback:
            self.take_counters()
        else:
            self._lost = self._received = 0

    def take_counters(self):
        """Atomically consume the interval while the AV worker keeps assembling."""
        if not self._congestion_feedback:
            raise RuntimeError('CONGESTION feedback disabled')
        with self._counter_lock:
            result = max(0, self._received), max(0, self._lost)
            self._lost = self._received = 0
            return result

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
        if self._congestion_feedback:
            with self._counter_lock:
                self._lost += max(0, unit_index - self.last_unit - 1)
        else:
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

    @property
    def fec_counters(self):
        """Per-stream totals, including when optional diagnostics are disabled."""
        return dict(self._fec_counters)

    def _count_fec(self, reason):
        self._fec_counters[reason] += 1
        if self._diagnostics is not None:
            if reason == 'insufficient_parity':
                self._diagnostics.increment('fec_insufficient_parity')
            else:
                self._diagnostics.fec(reason)

    def _handle_fec_packet(self, packet: AVPacket, units=None):
        # Keep the optional legacy audio path separate from video framing.
        if self._type == self.TYPE_AUDIO:
            return self._handle_audio_fec_packet(packet)
        if units is None:
            return None
        k, m = packet.frame_length_src, packet.frame_length_fec
        if len(units) < k:
            self._count_fec('insufficient_parity')
            return None
        if self._fec_decode is None:
            return None
        self._count_fec('attempts')
        try:
            if not 1 <= m or k + m > 256:
                raise ValueError('FEC dimensions exceed GF(256)')
            # Source prefix is the difference between coding size and wire size.
            # Parity has no prefix and is always the complete coding size.
            sizes = {len(p.data) + (int.from_bytes(p.data[:2], 'big') if i < k else 0)
                     for i, p in units.items()}
            if len(sizes) != 1:
                raise ValueError('Inconsistent FEC coding sizes')
            size = sizes.pop()
            if not 2 <= size <= 65537 or any(i < k and len(p.data) < 2 for i, p in units.items()):
                raise ValueError('Invalid FEC video size')
            blocks = [units[i].data.ljust(size, b'\0') if i in units else None
                      for i in range(k + m)]
            restored = self._fec_decode(blocks, k, m, size)
            if len(restored) != k or any(len(block) != size for block in restored):
                raise ValueError('Invalid FEC decoder output')
            payloads = []
            for block in restored:
                padding = int.from_bytes(block[:2], 'big')
                if padding > size - 2:
                    raise ValueError('Invalid recovered video padding')
                payloads.append(block[2:size - padding])
        except (ValueError, ArithmeticError) as err:
            self._count_fec('failed')
            _LOGGER.warning('FEC decode failed: %s', err)
            return None
        self._count_fec('recovered')
        return b''.join(payloads)

    def _handle_audio_fec_packet(self, packet):
        """Preserve the pre-existing optional pyjerasure audio behavior."""
        if not self._frame_bad_order and not self._missing:
            return
        if not packet.is_last or len(self._missing) > packet.frame_length_fec:
            return
        try:
            import pyjerasure
        except ModuleNotFoundError:
            return
        matrix = pyjerasure.Matrix('cauchy', packet.frame_length_src, packet.frame_length_fec, 8)
        size = pyjerasure.align_size(matrix, max(map(len, self._packets)))
        missing = tuple(self._missing)
        buf = b''.join(p.ljust(size, b'\0') for p in self._packets)
        try:
            restored = pyjerasure.decode_from_bytes(matrix, buf, missing, size)
        except Exception as err:  # Existing optional library can raise native wrapper errors.
            _LOGGER.error(err)
            return
        if restored:
            for index in missing:
                self._packets[index] = restored[size * index:size * (index + 1)].rstrip(b'\0')
            self._last_complete = packet.frame_index
            self._callback_done(b''.join(self._packets[:packet.frame_length_src]))

    def _flush_video(self, units, sample, complete):
        if self._congestion_feedback:
            previous_frame = self._frame
        else:
            # Exact legacy arithmetic; no feedback lock or source-range scan.
            self._received = (self._received + len(units)) & 0xffff
            self._lost = (self._lost + sample.frame_length - len(units)) & 0xffff
        next_expected = (self._last_complete + 1) & 0xffff
        if next_expected != sample.frame_index:
            self._callback_corrupt(next_expected, sample.frame_index)
        # Observe only after the existing assembly/FEC deadline. Never infer loss
        # from missing parity when all source units were delivered.
        missing_frame = self._frame >= 0 and ((sample.frame_index - self._frame) & 0xffff) > 1
        self._frame = sample.frame_index
        if complete:
            payload = b''.join(units[i].data[2:] for i in range(sample.frame_length_src))
        else:
            payload = self._handle_fec_packet(sample, units)
        if self._congestion_feedback:
            with self._counter_lock:
                self._received += len(units)
                # Count only source units still undelivered after FEC.
                if payload is None:
                    self._lost += sum(i not in units for i in range(sample.frame_length_src))
                if previous_frame >= 0:
                    gap = (sample.frame_index - previous_frame) & 0xffff
                    if 1 < gap < 0x8000:
                        self._lost += gap - 1
        if payload is not None:
            self._last_complete = sample.frame_index
            self._callback_done(self._header + payload)
        if (missing_frame or payload is None) and self._callback_loss is not None:
            self._callback_loss()
        if self._diagnostics is not None:
            self._diagnostics.au(payload is not None)

    def handle(self, packet: AVPacket):
        """Assemble out-of-order UDP units before feeding the frame decoder."""
        index = packet.frame_index
        if self._flushed_frame is not None:
            advance = (index - self._flushed_frame) & 0xffff
            if not 0 < advance < 0x8000:
                return
        if not 0 <= packet.unit_index < packet.frame_length <= 2048:
            return
        if self._type == self.TYPE_VIDEO:
            if not (0 < packet.frame_length_src <= packet.frame_length
                    and packet.frame_length_fec == packet.frame_length - packet.frame_length_src):
                return
            if len(packet.data) < 2 or len(packet.data) > 65537:
                return
        existing = self._pending_frames.get(index)
        if existing and self._type == self.TYPE_VIDEO:
            first = next(iter(existing.values()))
            if (first.frame_length, first.frame_length_src) != (packet.frame_length, packet.frame_length_src):
                return
        self._pending_frames.setdefault(index, {}).setdefault(packet.unit_index, packet)
        while self._pending_frames:
            oldest = min(self._pending_frames, key=lambda frame: (frame - index + 0x8000) & 0xffff)
            units = self._pending_frames[oldest]
            sample = next(iter(units.values()))
            source = sample.frame_length_src
            complete = 0 < source <= sample.frame_length and all(unit in units for unit in range(source))
            newest_delta = max((frame - oldest) & 0xffff for frame in self._pending_frames)
            recoverable = (self._type == self.TYPE_VIDEO and self._fec_decode is not None
                           and len(units) >= source)
            if not complete and not recoverable and newest_delta < 2 and len(units) < sample.frame_length:
                break
            self._pending_frames.pop(oldest)
            self._flushed_frame = oldest
            if self._type == self.TYPE_VIDEO:
                self._flush_video(units, sample, complete)
                continue
            if self._diagnostics is not None:
                self._diagnostic_au_complete = False
            for unit, fragment in sorted(units.items()):
                if not complete or unit < source:
                    self._handle_ordered(fragment)
            if self._diagnostics is not None:
                self._diagnostics.au(self._diagnostic_au_complete)

    def _handle_ordered(self, packet: AVPacket):
        if self._congestion_feedback:
            with self._counter_lock:
                self._received += 1
        else:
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
