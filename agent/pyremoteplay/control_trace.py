"""Temporary numeric-only control evidence; never logs packet contents."""
from __future__ import annotations

import os
import struct
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path

RECORD = struct.Struct("!QBQHffffB")
MAX_BYTES = 8 * 1024 * 1024
MAX_SECONDS = 600
DEFAULT_SECONDS = 120
AXES = ("left_x", "left_y", "right_x", "right_y")


class _Producer:
    def __init__(self, capacity):
        self.buffer = bytearray(capacity * RECORD.size)
        self.used = self.dropped = 0
        self.lock = threading.Lock()


class TracedFeedback(bytes):
    """Only numeric metadata travels with this exact serialized operation."""


class ControlTrace:
    def __init__(self, *, seconds=DEFAULT_SECONDS, max_bytes=MAX_BYTES, clock=time.monotonic_ns):
        if not 0 < seconds <= MAX_SECONDS or not 4 * RECORD.size <= max_bytes <= MAX_BYTES:
            raise ValueError("Invalid control trace limits")
        self.clock = clock
        self.deadline = clock() + int(seconds * 1_000_000_000)
        capacity = (max_bytes // RECORD.size - 2) // 2
        self.rx = _Producer(capacity)
        self.tx = _Producer(capacity)
        self.closed = False
        self.exported = False
        self.context = threading.local()
        self.origin_token = object()
        self._summary_offsets = [0, 0]
        self._summary_rx = OrderedDict()
        self._summary_feedback = OrderedDict()

    @classmethod
    def from_environment(cls):
        if os.environ.get("CONTROL_TRACE_ENABLED", "false").lower() != "true":
            return None
        try:
            return cls(seconds=int(os.environ.get("CONTROL_TRACE_SECONDS", DEFAULT_SECONDS)))
        except (MemoryError, ValueError, OverflowError):
            return None  # Optional evidence must not prevent a session.

    def _record(self, producer, stage, browser, feedback, axes, validity):
        if self.closed:
            return
        now = self.clock()
        if now >= self.deadline:
            return
        # Telemetry only: never wait for export or another producer.
        if not producer.lock.acquire(False):
            producer.dropped += 1
            return
        try:
            if self.closed:
                return
            if producer.used == len(producer.buffer):
                producer.dropped += 1
                return
            RECORD.pack_into(producer.buffer, producer.used, now, stage,
                             browser, feedback, *axes, validity)
            producer.used += RECORD.size
        finally:
            producer.lock.release()

    def receive(self, command, sequence):
        if command["type"] == "state":
            axes = tuple(float(command["axes"][name]) for name in AXES)
            mask = 15
        elif command["type"] == "axis":
            index = AXES.index(command["name"])
            axes = tuple(command["value"] if i == index else 0 for i in range(4))
            mask = 1 << index
        else:
            return
        self._record(self.rx, 1, sequence or 0, 0, axes, mask | (16 if sequence is not None else 0))

    def applied(self, command, sequence):
        """Stage 5: batch entry, before any driver callback."""
        self.command(command, sequence, 5)

    def command(self, command, sequence, stage):
        if command['type'] == 'state':
            axes, mask = tuple(command['axes'][name] for name in AXES), 15
        elif command['type'] == 'axis':
            index = AXES.index(command['name'])
            axes = tuple(command['value'] if i == index else 0 for i in range(4))
            mask = 1 << index
        else:
            return
        self._record(self.rx, stage, sequence or 0, 0, axes,
                     mask | (16 if sequence is not None else 0))

    def snapshot(self, sequence, state, origins):
        # Do not make the existing feedback overflow fail before its send/filter.
        if not 0 <= sequence <= 65535:
            return
        axes = (state.left.x, state.left.y, state.right.x, state.right.y)
        self._record(self.tx, 6, 0, sequence, axes, 47)
        for i, origin in enumerate(origins):
            if origin is not None:
                owner, browser, value = origin
                if owner is not self.origin_token:
                    continue
                self._record(self.tx, 8, browser or 0, sequence,
                             tuple(value if j == i else 0 for j in range(4)),
                             32 | (1 << i) | (16 if browser is not None else 0))

    def loop_started(self, sequence, state):
        if not 0 <= sequence <= 65535:
            return
        self._record(self.tx, 7, 0, sequence,
                     (state.left.x, state.left.y, state.right.x, state.right.y), 47)

    def summary(self):
        """Copy bounded numeric evidence outside input/transport; no writer waits."""
        rows = []
        for i, producer in enumerate((self.rx, self.tx)):
            end = producer.used
            rows.extend(RECORD.iter_unpack(producer.buffer[self._summary_offsets[i]:end]))
            self._summary_offsets[i] = end
        counts = {}
        delays = {}
        edges = {'inicio': 0, 'soltura': 0}
        previous = getattr(self, '_summary_axes', {})

        def delay(name, start, end):
            if start is not None and end >= start:
                delays.setdefault(name, []).append((end - start) / 1_000_000)

        for row in sorted(rows, key=lambda row: row[0]):
            now, stage, browser, feedback = row[:4]
            counts[str(stage)] = counts.get(str(stage), 0) + 1
            if stage == 1:
                for i, value in enumerate(row[4:8]):
                    if row[8] & (1 << i):
                        old = previous.get(i, 0)
                        edges['inicio'] += int(old == 0 and value != 0)
                        edges['soltura'] += int(old != 0 and value == 0)
                        kind = 'inicio' if old == 0 and value != 0 else 'soltura' if old != 0 and value == 0 else 'movimento'
                        if row[8] & 16:
                            self._summary_rx[browser, i] = (now, kind, False)
                        previous[i] = value
            elif stage == 5 and row[8] & 16:
                sources = {self._summary_rx[browser, i][0] for i in range(4)
                           if row[8] & (1 << i) and (browser, i) in self._summary_rx}
                for start in sources:
                    delay('rx_aplicacao', start, now)
            elif stage == 6:
                self._summary_feedback[feedback] = (now, None)
            elif stage == 8 and row[8] & 16:
                for i in range(4):
                    source = self._summary_rx.get((browser, i))
                    if row[8] & (1 << i) and source is not None and not source[2]:
                        delay('rx_snapshot_' + source[1], source[0], now)
                        self._summary_rx[browser, i] = (*source[:2], True)
            elif stage == 7:
                snapshot = self._summary_feedback.get(feedback)
                if snapshot is not None:
                    delay('snapshot_loop', snapshot[0], now)
                    self._summary_feedback[feedback] = (snapshot[0], now)
            elif stage == 2:
                snapshot = self._summary_feedback.get(feedback)
                if snapshot is not None:
                    delay('loop_tx', snapshot[1], now)
            for history in (self._summary_rx, self._summary_feedback):
                if len(history) > 4096:
                    history.popitem(last=False)
        self._summary_axes = previous
        timings = {name: dict(n=len(values), media_ms=round(sum(values) / len(values), 3),
                             max_ms=round(max(values), 3)) for name, values in delays.items()}
        return dict(estagios=counts, atrasos=timings, **edges, rx_perdidos=self.rx.dropped,
                    tx_perdidos=self.tx.dropped, expirado=self.clock() >= self.deadline)

    def wrap(self, data, metadata):
        result = TracedFeedback(data)
        result.control_trace = self
        result.control_metadata = metadata
        return result

    def sent(self, metadata, stage):
        sequence, *axes = metadata
        self._record(self.tx, stage, 0, sequence, axes, 47)

    def close(self):
        self.closed = True

    def export(self, directory):
        """Call outside input/transport; closed evidence is immutable to writers."""
        self.close()
        with self.rx.lock, self.tx.lock:
            if self.exported:
                return None
            Path(directory).mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(prefix="control-", suffix=".bin", dir=directory, delete=False) as out:
                for stage, producer in ((9, self.rx), (10, self.tx)):
                    out.write(memoryview(producer.buffer)[:producer.used])
                    out.write(RECORD.pack(0, stage, producer.dropped, 0, 0, 0, 0, 0, 0))
                path = Path(out.name)
            self.exported = True
            return path
