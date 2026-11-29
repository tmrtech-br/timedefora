# SPDX-License-Identifier: AGPL-3.0-only
"""Fila de access units Annex-B para um sender WebRTC, com recuperação por IDR."""
from __future__ import annotations

import asyncio
import fractions
import re
import threading
import time
from collections import deque

START_CODE = re.compile(b'\x00\x00(?:\x00)?\x01')
VIDEO_CLOCK = fractions.Fraction(1, 90000)


class EncodedH264Buffer:
    def __init__(self, max_frames=6):
        self._lock = threading.Lock()
        self._frames = deque()
        self._limit = max_frames
        self._counter = 0
        self._parameters = {}
        self._needs_idr = True
        self.dropped = 0
        self.valid_frames = 0

    @staticmethod
    def nal_units(data):
        matches = list(START_CODE.finditer(data))
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(data)
            if match.end() < end:
                yield data[match.end()] & 31, data[match.start():end]

    @classmethod
    def nal_types(cls, data):
        return tuple(kind for kind, _ in cls.nal_units(data))

    def _invalidate(self):
        self.dropped += len(self._frames)
        self._frames.clear()
        self._needs_idr = True

    def discontinuity(self):
        with self._lock:
            self._invalidate()

    def push(self, raw, *, arrival=None):
        if not isinstance(raw, bytes) or not 4 < len(raw) <= 2_000_000:
            return False
        units = list(self.nal_units(raw))
        types = {kind for kind, _ in units}
        with self._lock:
            for kind, unit in units:
                if kind in (7, 8):
                    self._parameters[kind] = unit.rstrip(b'\x00')
            if not types.intersection((1, 5)):
                return False
            if len(self._frames) >= self._limit:
                self._invalidate()
            if self._needs_idr and (5 not in types or self._parameters.keys() != {7, 8}):
                self.dropped += 1
                return False
            if 5 in types:
                if not {7, 8}.issubset(types):
                    raw = b''.join(self._parameters[kind] for kind in (7, 8) if kind not in types) + raw
                self._needs_idr = False
            self._counter += 1
            self._frames.append((self._counter, raw, time.monotonic() if arrival is None else arrival))
            self.valid_frames += 1
            return True

    def _pop(self, last_counter):
        with self._lock:
            while self._frames and self._frames[0][0] <= last_counter:
                self._frames.popleft()
            return self._frames.popleft() if self._frames else None

    def next_frame(self, last_counter):
        item = self._pop(last_counter)
        return item[:2] if item else None

    def make_track(self, request_idr, fallback_track):
        import av
        from aiortc import MediaStreamTrack
        from aiortc.mediastreams import MediaStreamError

        buffer = self
        buffer.discontinuity()

        class H264Track(MediaStreamTrack):
            kind = 'video'

            def __init__(self):
                super().__init__()
                self.seq = 0
                self.start = time.monotonic()
                self.last_pts = -1
                self.last_request = float('-inf')
                self.fallback = False
                self.sent = deque(maxlen=90)
                self.recent_bytes = deque(maxlen=120)

            def request_keyframe(self):
                now = time.monotonic()
                if now - self.last_request >= 1:
                    self.last_request = now
                    request_idr()

            def configure_codec(self, codec):
                self.negotiated_profile = codec.parameters.get('profile-level-id')
                if codec.mimeType.lower() != 'video/h264' or not self.negotiated_profile:
                    self.use_fallback()

            def _compatible(self, data):
                from aiortc.sdp import parse_h264_profile_level_id

                for kind, unit in buffer.nal_units(data):
                    if kind != 7:
                        continue
                    header = START_CODE.match(unit).end() + 1
                    try:
                        src, level = parse_h264_profile_level_id(unit[header:header + 3].hex())
                        dst, limit = parse_h264_profile_level_id(self.negotiated_profile)
                        if src != dst or level.value > limit.value:
                            return False
                    except (TypeError, ValueError):
                        return False
                return True

            def apply_bandwidth(self, bitrate):
                now = time.monotonic()
                recent = [(t, size) for t, size in self.recent_bytes if now - t <= 2]
                if recent and now - recent[0][0] >= 1:
                    actual = sum(size for _, size in recent) * 8 / (now - recent[0][0])
                    if actual > bitrate * 1.15:
                        self.use_fallback()

            def use_fallback(self):
                self.fallback = True

            def _stamp(self, frame, clock):
                self.last_pts = max(self.last_pts + 1, round((clock - self.start) * 90000))
                frame.pts, frame.time_base = self.last_pts, VIDEO_CLOCK
                self.sent.append(time.monotonic())
                return frame

            async def recv(self):
                deadline = time.monotonic() + 2
                while self.readyState == 'live':
                    if self.fallback or time.monotonic() >= deadline:
                        self.use_fallback()
                        return self._stamp(await fallback_track.recv(), time.monotonic())
                    item = buffer._pop(self.seq)
                    if item is not None:
                        self.seq, data, arrival = item
                        if not self._compatible(data):
                            self.use_fallback()
                            continue
                        self.recent_bytes.append((time.monotonic(), len(data)))
                        return self._stamp(av.Packet(data), arrival)
                    if buffer._needs_idr:
                        self.request_keyframe()
                    await asyncio.sleep(.004)
                raise MediaStreamError('Trilha H.264 encerrada.')

            def fps(self):
                now = time.monotonic()
                return sum(now - instant <= 3 for instant in self.sent) / 3

            def stop(self):
                fallback_track.stop()
                super().stop()

        return H264Track()
