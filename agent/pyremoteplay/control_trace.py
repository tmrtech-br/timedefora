"""Temporary numeric-only control evidence; never logs packet contents."""
from __future__ import annotations

import os
import struct
import tempfile
import threading
import time
from pathlib import Path

RECORD = struct.Struct("!QBQHffffB")
MAX_BYTES = 8 * 1024 * 1024
MAX_SECONDS = 120
AXES = ("left_x", "left_y", "right_x", "right_y")


class _Producer:
    def __init__(self, capacity):
        self.buffer = bytearray(capacity * RECORD.size)
        self.used = self.dropped = 0
        self.lock = threading.Lock()


class TracedFeedback(bytes):
    """Only numeric metadata travels with this exact serialized operation."""


class ControlTrace:
    def __init__(self, *, seconds=MAX_SECONDS, max_bytes=MAX_BYTES, clock=time.monotonic_ns):
        if not 0 < seconds <= MAX_SECONDS or not 4 * RECORD.size <= max_bytes <= MAX_BYTES:
            raise ValueError("Invalid control trace limits")
        self.clock = clock
        self.deadline = clock() + int(seconds * 1_000_000_000)
        capacity = (max_bytes // RECORD.size - 2) // 2
        self.rx = _Producer(capacity)
        self.tx = _Producer(capacity)
        self.closed = False
        self.exported = False

    @classmethod
    def from_environment(cls):
        if os.environ.get("CONTROL_TRACE_ENABLED", "false").lower() != "true":
            return None
        try:
            return cls()
        except MemoryError:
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
