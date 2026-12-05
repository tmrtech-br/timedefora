# SPDX-License-Identifier: AGPL-3.0-only
"""Fila de access units Annex-B para um sender WebRTC, com recuperação por IDR."""
from __future__ import annotations

import asyncio
import fractions
import logging
import re
import threading
import time
from collections import deque

START_CODE = re.compile(b'\x00\x00(?:\x00)?\x01')
VIDEO_CLOCK = fractions.Fraction(1, 90000)
log = logging.getLogger(__name__)


def log_repasse(track, cause, details, *values):
    """Uma mensagem por causa e trilha; somente metadados técnicos permitidos."""
    diagnostics = getattr(track, 'video_diagnostics', None)
    if diagnostics is not None and cause != 'ativo':
        diagnostics.fallback(cause)
    logged = getattr(track, '_h264_repasse_logged', None)
    if logged is None:
        logged = track._h264_repasse_logged = set()
    if cause not in logged:
        logged.add(cause)
        log.info('h264_repasse causa=%s ' + details, cause, *values)


def _profile_hex(value):
    return value.lower() if isinstance(value, str) and re.fullmatch('[0-9a-fA-F]{6}', value) else 'invalido'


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
        self.received_frames = 0
        self.idr_frames = 0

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
            self.received_frames += 1
            self.idr_frames += int(5 in types)
            if len(self._frames) >= self._limit:
                self._invalidate()
            if self._needs_idr and (5 not in types or self._parameters.keys() != {7, 8}):
                self.dropped += 1
                return False
            if 5 in types:
                raw = (self._parameters[7] + self._parameters[8]
                       + b''.join(unit for kind, unit in units if kind not in (7, 8)))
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
                with buffer._lock:
                    self.initial_received = buffer.received_frames
                    self.initial_dropped = buffer.dropped
                    self.initial_idr = buffer.idr_frames

            def request_keyframe(self):
                now = time.monotonic()
                if now - self.last_request >= 1:
                    self.last_request = now
                    request_idr()

            def configure_codec(self, codec):
                self.negotiated_profile = codec.parameters.get('profile-level-id')
                if codec.mimeType.lower() != 'video/h264' or not self.negotiated_profile:
                    log_repasse(self, 'sem_profile' if not self.negotiated_profile else 'codec_negociado',
                                'acao=recodificar')
                    self.use_fallback()

            def _compatible(self, data):
                from aiortc.sdp import parse_h264_profile_level_id

                for kind, unit in buffer.nal_units(data):
                    if kind != 7:
                        continue
                    header = START_CODE.match(unit).end() + 1
                    source_profile = unit[header:header + 3].hex()
                    try:
                        src, level = parse_h264_profile_level_id(source_profile)
                        dst, limit = parse_h264_profile_level_id(self.negotiated_profile)
                        if src != dst or level.value > limit.value:
                            log_repasse(self, 'perfil_nivel', 'origem=%s negociado=%s acao=recodificar',
                                        source_profile, _profile_hex(self.negotiated_profile))
                            return False
                    except (TypeError, ValueError):
                        log_repasse(self, 'perfil_nivel', 'origem=%s negociado=%s acao=recodificar',
                                    source_profile, _profile_hex(self.negotiated_profile))
                        return False
                return True

            def apply_bandwidth(self, bitrate):
                now = time.monotonic()
                recent = [(t, size) for t, size in self.recent_bytes if now - t <= 2]
                if recent and now - recent[0][0] >= 1:
                    actual = sum(size for _, size in recent) * 8 / (now - recent[0][0])
                    if actual > bitrate * 1.15:
                        log_repasse(self, 'banda', 'origem_bps=%.0f remb_bps=%s acao=recodificar', actual, bitrate)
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
                        if not self.fallback:
                            with buffer._lock:
                                diagnostic = (buffer.idr_frames == self.initial_idr,
                                              7 not in buffer._parameters, 8 not in buffer._parameters,
                                              buffer.received_frames - self.initial_received,
                                              buffer.dropped - self.initial_dropped)
                            log_repasse(self, 'prazo',
                                        'prazo_s=2 falta_idr=%s falta_sps=%s falta_pps=%s '
                                        'entraram=%s descartados=%s acao=recodificar',
                                        *(str(v).lower() for v in diagnostic))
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
