# SPDX-License-Identifier: AGPL-3.0-only
"""Fila de access units Annex-B para um sender WebRTC, com recuperação por IDR."""
from __future__ import annotations

import asyncio
import fractions
import logging
import math
import re
import threading
import time
import weakref
from collections import deque
from functools import wraps

START_CODE = re.compile(b'\x00\x00(?:\x00)?\x01')
VIDEO_CLOCK = fractions.Fraction(1, 90000)
log = logging.getLogger(__name__)

# Three seconds cover brief REMB/keyframe bursts; a one-second feedback gap
# breaks continuity. Recovery needs 30% headroom for ten seconds, then a fresh
# IDR. Thirty-second dwell (except damage) and three fallbacks bound oscillation.
BANDWIDTH_MARGIN = 1.15
LOW_BANDWIDTH_SECONDS = 3.0
FEEDBACK_MAX_AGE = 1.0
RECOVERY_MARGIN = 1.3
RECOVERY_SECONDS = 10.0
MODE_COOLDOWN_SECONDS = 30.0
MAX_FALLBACKS = 3
# RR loss is direct evidence; isolated NACK/PLI can be ordinary repair.
DAMAGE_WINDOW_SECONDS = 1.0
REPEATED_FEEDBACK_COUNT = 2
DAMAGE_MAX_EVENTS = 32
# Growing queue age >=150 ms indicates damage; reject recovery IDR older than
# 250 ms so cached frames cannot reintroduce latency on the live timeline.
QUEUE_DAMAGE_SECONDS = .15
RECOVERY_IDR_MAX_AGE = .25
# A lost/limited request must not strand recovery. Space retries by two seconds;
# after three attempts require a new ten-second stability window, avoiding bursts.
RECOVERY_IDR_TIMEOUT_SECONDS = 2.0
RECOVERY_IDR_MAX_ATTEMPTS = 3
# Same two-second / 120-frame source window as the existing measurement.
SOURCE_WINDOW_SECONDS = 2.0
SOURCE_MIN_SECONDS = 1.0
SOURCE_MAX_FRAMES = 120


def _state_locked(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._state_lock:
            return method(self, *args, **kwargs)
    return locked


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
        self.idr_tracks = weakref.WeakSet()
        # Source bytes remain observable while fallback consumes decoded frames.
        self._source_bytes = deque(maxlen=SOURCE_MAX_FRAMES)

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
            self._source_bytes.append((time.monotonic(), len(raw)))
            self.idr_frames += int(5 in types)
            if 5 in types:
                now = time.monotonic()
                for track in tuple(self.idr_tracks):
                    track.idr_arrived(now, len(raw))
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
                self.bandwidth_low_since = None
                self.bandwidth_samples = deque(maxlen=64)
                self.bandwidth_low_count = 0
                self.idr_requested_at = None
                self.first_packet = False
                self.idr_arrival = None
                self._state_lock = threading.RLock()
                self.tolerant_enabled = False
                self.low_seconds = LOW_BANDWIDTH_SECONDS
                self.n8_remb_enabled = False
                self.ramp_since = self.remb_growth_at = self.previous_remb = None
                self.ramp_persistent_since = None
                self.ramp_grace_seconds = 25.0
                self.ramp_growth_seconds = 2.0
                self.session_ceiling_bps = None
                self.fallback_count = self.recovery_count = 0
                self.mode_since = self.start
                self.last_change = None
                self._reset_recovery()
                self.recoverable = False
                self.damage = deque(maxlen=DAMAGE_MAX_EVENTS)
                self.queue_age = 0
                self.pending_fallback = None
                self._fallback_retry_at = 0.0
                self._fallback_block_direct = False
                self.on_fallback_request = lambda: True
                self.on_fallback_frame = lambda: None
                self.on_direct_resumed = lambda: None
                self.on_video_blocked = lambda blocked: None
                self._video_blocked = False
                self._force_fallback_idr = False
                with buffer._lock:
                    self.initial_received = buffer.received_frames
                    self.initial_dropped = buffer.dropped
                    self.initial_idr = buffer.idr_frames

            def request_keyframe(self):
                if self.tolerant_enabled and self.readyState != 'live':
                    return
                now = time.monotonic()
                if now - self.last_request >= 1:
                    self.last_request = now
                    try:
                        result = request_idr()
                    except Exception:
                        self.record_idr_request('erro')
                    else:
                        if result != 'agendado':
                            self.record_idr_request(result if result in ('enviado', 'ignorado') else 'ignorado')

            def record_idr_request(self, result):
                now = time.monotonic()
                if result == 'enviado':
                    self.idr_requested_at = now
                log.info('h264_repasse causa=idr_pedido resultado=%s desde_inicio_ms=%.1f',
                         result, (now - self.start) * 1000)

            def first_packet_sent(self):
                if self.first_packet:
                    return
                self.first_packet = True
                now = time.monotonic()
                arrival = self.idr_arrival
                log_repasse(self, 'ativo',
                            'primeiro_pacote_enviado=true pedido_pacote_ms=%s idr_pacote_ms=%s',
                            self._elapsed(self.idr_requested_at, now), self._elapsed(arrival, now))

            def idr_arrived(self, now, size):
                if self.readyState != 'live':
                    return
                self.idr_arrival = now
                diagnostics = getattr(self, 'video_diagnostics', None)
                if diagnostics is not None and getattr(diagnostics, '_measure_collection', False):
                    try:
                        diagnostics.source_idr(now, size)
                    except Exception:
                        log.debug('IDR measurement unavailable.', exc_info=True)
                log.info('h264_repasse causa=idr_chegada nal=5 desde_inicio_ms=%.1f pedido_idr_ms=%s',
                         (now - self.start) * 1000, self._elapsed(self.idr_requested_at, now))

            @staticmethod
            def _elapsed(start, end):
                return 'ausente' if start is None else f'{(end - start) * 1000:.1f}'

            def configure_codec(self, codec):
                self.negotiated_profile = codec.parameters.get('profile-level-id')
                if codec.mimeType.lower() != 'video/h264' or not self.negotiated_profile:
                    log_repasse(self, 'sem_profile' if not self.negotiated_profile else 'codec_negociado',
                                'acao=recodificar')
                    self.use_fallback('codec_incompativel', block_direct=True)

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

            @_state_locked
            def configure_tolerance(self, enabled, low_seconds=LOW_BANDWIDTH_SECONDS):
                if type(enabled) is not bool:
                    raise ValueError('enabled deve ser booleano')
                if (type(low_seconds) not in (int, float) or not math.isfinite(low_seconds)
                        or low_seconds < LOW_BANDWIDTH_SECONDS):
                    raise ValueError('low_seconds deve ser finito e >= 3')
                self.tolerant_enabled, self.low_seconds = enabled, low_seconds

            @_state_locked
            def configure_n8_remb(self, enabled, *, grace_seconds=25.0,
                                  growth_seconds=2.0, ceiling_bps=None):
                if type(enabled) is not bool:
                    raise ValueError('enabled deve ser booleano')
                for name, value, maximum in (('grace_seconds', grace_seconds, 60),
                                             ('growth_seconds', growth_seconds, 30)):
                    if (type(value) not in (int, float) or not math.isfinite(value)
                            or not 0 < value <= maximum):
                        raise ValueError(f'{name} deve ser finito e estar em (0, {maximum}]')
                if ceiling_bps is not None and (type(ceiling_bps) not in (int, float)
                        or not math.isfinite(ceiling_bps) or ceiling_bps <= 0):
                    raise ValueError('teto REMB deve ser positivo e finito')
                if enabled and ceiling_bps is None:
                    raise ValueError('teto da sessao obrigatorio')
                self.n8_remb_enabled = enabled
                self.ramp_grace_seconds, self.ramp_growth_seconds = grace_seconds, growth_seconds
                self.session_ceiling_bps = ceiling_bps
                self.ramp_since = self.remb_growth_at = self.previous_remb = None
                self.ramp_persistent_since = None

            @_state_locked
            def report_damage(self, cause):
                if not self.tolerant_enabled or self.readyState != 'live':
                    return
                now = time.monotonic()
                self.damage.append((now, cause))
                self._reset_recovery()
                if self.bandwidth_low_since is not None:
                    self._check_bandwidth(now)

            def _has_damage(self, now):
                recent = [cause for at, cause in self.damage
                          if now - at <= DAMAGE_WINDOW_SECONDS
                          and self.bandwidth_low_since is not None
                          and at >= self.bandwidth_low_since]
                return (any(c in ('perda', 'fila') for c in recent)
                        or any(recent.count(c) >= REPEATED_FEEDBACK_COUNT for c in ('nack', 'pli')))

            @_state_locked
            def apply_bandwidth(self, bitrate):
                if self.readyState != 'live' or (self.fallback and not self.tolerant_enabled
                                                    and not getattr(self, 'n12_policy_enabled', False)):
                    return
                now = time.monotonic()
                source = self.recent_bytes
                if self.fallback and (self.tolerant_enabled or getattr(self, 'n12_policy_enabled', False)):
                    with buffer._lock:
                        source = tuple(buffer._source_bytes) or tuple(source)
                recent = [(t, size) for t, size in source if now - t <= SOURCE_WINDOW_SECONDS]
                if recent and now - recent[0][0] >= SOURCE_MIN_SECONDS:
                    actual = sum(size for _, size in recent) * 8 / (now - recent[0][0])
                    low = actual > bitrate * BANDWIDTH_MARGIN
                    # A lone stale REMB cannot confirm a new congestion episode.
                    if self.bandwidth_samples and now - self.bandwidth_samples[-1][0] > 1:
                        self.bandwidth_low_since = None
                        self.bandwidth_low_count = 0
                        self._reset_recovery()
                    if self.n8_remb_enabled:
                        if self.bandwidth_samples and now - self.bandwidth_samples[-1][0] > 1:
                            self.ramp_since = self.remb_growth_at = self.previous_remb = None
                            self.ramp_persistent_since = None
                        if self.previous_remb is not None and bitrate > self.previous_remb:
                            self.remb_growth_at = now
                        self.previous_remb = bitrate
                        if low:
                            if self.ramp_since is None:
                                self.ramp_since = now
                        else:
                            self.ramp_since = self.ramp_persistent_since = None
                    self.bandwidth_samples.append((now, actual, bitrate))
                    while self.bandwidth_samples and now - self.bandwidth_samples[0][0] > 1:
                        self.bandwidth_samples.popleft()
                    log.info('h264_repasse causa=remb desde_inicio_ms=%.1f origem_bps=%.0f '
                             'remb_bps=%s insuficiente=%s', (now - self.start) * 1000,
                             actual, bitrate, str(low).lower())
                    if low:
                        if self.bandwidth_low_since is None:
                            self.bandwidth_low_since = now
                        self.bandwidth_low_count += 1
                    else:
                        self.bandwidth_low_since = None
                        self.bandwidth_low_count = 0
                    if self.fallback and (self.tolerant_enabled or getattr(self, 'n12_policy_enabled', False)):
                        threshold = actual * RECOVERY_MARGIN
                        if self.n8_remb_enabled:
                            threshold = min(threshold, self.session_ceiling_bps)
                        stable = (self.recoverable and bitrate >= threshold
                                  and now - recent[-1][0] <= FEEDBACK_MAX_AGE)
                        if stable:
                            if self.recovery_since is None:
                                self.recovery_since = now
                        else:
                            self._reset_recovery()
                        return
                    self._check_bandwidth(now, confirm=True)

            @_state_locked
            def _check_bandwidth(self, now, *, confirm=False):
                if getattr(self, 'n12_policy_enabled', False):
                    return
                if self.readyState != 'live' or self.fallback:
                    return
                if self.tolerant_enabled:
                    if self.bandwidth_low_since is None:
                        return
                    if now - self.bandwidth_samples[-1][0] > FEEDBACK_MAX_AGE:
                        self.bandwidth_low_since = None
                        self.bandwidth_low_count = 0
                        return
                    damaged = self._has_damage(now)
                    low_since = self.bandwidth_low_since
                    if (self.n8_remb_enabled and self.ramp_since is not None
                            and self.remb_growth_at is not None):
                        grace_end = self.ramp_since + self.ramp_grace_seconds
                        if (now < grace_end and now - self.remb_growth_at <= self.ramp_growth_seconds
                                and self.bandwidth_samples[-1][2] < self.bandwidth_samples[-1][1]):
                            # Keep low_since for immediate damage, delay only persistence.
                            self.ramp_persistent_since = now
                            low_since = now
                        elif now >= grace_end:
                            low_since = max(low_since, grace_end)
                    if self.n8_remb_enabled and self.ramp_persistent_since is not None:
                        low_since = max(low_since, self.ramp_persistent_since)
                    persistent = now - low_since >= self.low_seconds
                    cooled = self.last_change is None or now - self.last_change >= MODE_COOLDOWN_SECONDS
                    if damaged or (cooled and persistent):
                        if self.n8_remb_enabled:
                            log.info('h264_repasse causa=remb_carencia '
                                     'desde_inicio_ms=%.1f episodio_ms=%s crescimento_ms=%s '
                                     'persistencia_ms=%.1f carencia_s=%s dano=%s',
                                     (now - self.start) * 1000,
                                     self._elapsed(self.ramp_since, now),
                                     self._elapsed(self.remb_growth_at, now),
                                     (now - low_since) * 1000, self.ramp_grace_seconds,
                                     str(damaged).lower())
                        self.use_fallback('dano' if damaged else 'banda_persistente')
                    return
                if self.bandwidth_low_since is None or self.bandwidth_low_count < 2:
                    return
                elapsed = now - self.bandwidth_low_since
                if elapsed >= (0.5 if confirm else 1.0):
                    _, actual, bitrate = self.bandwidth_samples[-1]
                    log_repasse(self, 'banda',
                                'origem_bps=%.0f remb_bps=%s janela_ms=%.1f amostras=%s '
                                'serie=%s acao=recodificar', actual, bitrate, elapsed * 1000,
                                self.bandwidth_low_count,
                                [(round((t - self.start) * 1000), round(src), remb)
                                 for t, src, remb in self.bandwidth_samples])
                    self.use_fallback()

            def _transition_log(self, cause, now):
                if (getattr(self, 'video_diagnostics', None) is not None
                        or getattr(self, 'n8_lab_logging', False) is True):
                    log.info('h264_repasse causa=%s duracao_modo_s=%.3f quedas=%s voltas=%s',
                             cause, now - self.mode_since, self.fallback_count, self.recovery_count)
                self.mode_since = now

            @_state_locked
            def use_fallback(self, cause=None, *, block_direct=False):
                if self.readyState != 'live':
                    return
                if self.fallback:
                    if cause is None:
                        self.recoverable = False
                    return
                self._fallback_block_direct = self._fallback_block_direct or block_direct
                if not self.on_fallback_request():
                    self.pending_fallback = (cause, self._fallback_block_direct)
                    self._fallback_retry_at = time.monotonic() + 0.5
                    self._report_blocked(self._fallback_block_direct)
                    return False
                self.pending_fallback = None
                self._fallback_block_direct = False
                self._report_blocked(False)
                if self.tolerant_enabled or getattr(self, 'n12_policy_enabled', False):
                    now = time.monotonic()
                    self.fallback_count += 1
                    self.recoverable = cause is not None and self.fallback_count < MAX_FALLBACKS
                    self.last_change = now
                    self._reset_recovery()
                    self._force_fallback_idr = True
                    self._transition_log(cause or 'fallback_definitivo', now)
                self.fallback = True

            def _report_blocked(self, blocked):
                """Só muda quando o jogador passa a ficar, ou deixa de ficar, sem imagem."""
                if blocked != self._video_blocked:
                    self._video_blocked = blocked
                    self.on_video_blocked(blocked)

            @_state_locked
            def retry_pending_fallback(self, *, force=False):
                if self.pending_fallback is not None and (force or time.monotonic() >= self._fallback_retry_at):
                    cause, block_direct = self.pending_fallback
                    self.use_fallback(cause, block_direct=block_direct)

            def _reset_recovery(self):
                self.recovery_since = self.recovery_armed = None
                self.recovery_attempts = 0

            def _arm_recovery(self, now):
                self.recovery_armed = now
                self.recovery_attempts += 1
                buffer.discontinuity()
                self.request_keyframe()  # Existing shared _IdrLimiter in DirectLink.

            def _retry_recovery(self, now):
                if now - self.recovery_armed < RECOVERY_IDR_TIMEOUT_SECONDS:
                    return
                if self.recovery_attempts >= RECOVERY_IDR_MAX_ATTEMPTS:
                    self._reset_recovery()  # Next fresh REMB starts a new stable window.
                else:
                    self._arm_recovery(now)

            @_state_locked
            def _recovery_packet(self, now):
                if (getattr(self, 'n12_policy_enabled', False) and not getattr(self, 'n12_recovery_ready', False)):
                    return None
                if (not (self.tolerant_enabled or getattr(self, 'n12_policy_enabled', False))
                        or not self.recoverable or self.readyState != 'live'):
                    return None
                fresh = self.bandwidth_samples and now - self.bandwidth_samples[-1][0] <= FEEDBACK_MAX_AGE
                if not fresh:
                    self._reset_recovery()
                    return None
                if (self.recovery_since is None or now - self.recovery_since < RECOVERY_SECONDS
                        or now - self.last_change < MODE_COOLDOWN_SECONDS):
                    return None
                if self.recovery_armed is None:
                    self._arm_recovery(now)
                    return None
                item = buffer._pop(self.seq)
                if item is None:
                    self._retry_recovery(now)
                    return None
                self.seq, data, arrival = item
                if (arrival < self.recovery_armed or now - arrival > RECOVERY_IDR_MAX_AGE
                        or 5 not in buffer.nal_types(data)):
                    self._retry_recovery(now)
                    return None
                if not self._compatible(data):
                    self.recoverable = False
                    return None
                self.fallback = False
                self.recovery_count += 1
                self.ramp_since = self.remb_growth_at = self.previous_remb = None
                self.ramp_persistent_since = None
                self.last_change = now
                self.bandwidth_low_since = None
                self.bandwidth_low_count = 0
                self._reset_recovery()
                with buffer._lock:
                    self.recent_bytes.clear()
                    self.recent_bytes.extend(buffer._source_bytes)
                self.first_packet = False
                self._h264_repasse_logged = getattr(self, '_h264_repasse_logged', set()) - {'ativo'}
                self._transition_log('volta_idr', now)
                self.on_direct_resumed()
                return self._stamp(av.Packet(data), arrival)

            def _stamp(self, frame, clock):
                self.last_pts = max(self.last_pts + 1, round((clock - self.start) * 90000))
                frame.pts, frame.time_base = self.last_pts, VIDEO_CLOCK
                self.sent.append(time.monotonic())
                return frame

            async def recv(self):
                deadline = time.monotonic() + 2
                while self.readyState == 'live':
                    self.retry_pending_fallback()
                    if self.pending_fallback and self._fallback_block_direct:
                        await asyncio.sleep(0.05)
                        continue
                    self._check_bandwidth(time.monotonic())
                    if self.fallback or time.monotonic() >= deadline:
                        packet = self._recovery_packet(time.monotonic()) if self.fallback else None
                        if packet is not None:
                            return packet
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
                        if not self.fallback:
                            self.use_fallback('sem_quadros', block_direct=True)
                        if not self.fallback:
                            await asyncio.sleep(0.05)
                            deadline = time.monotonic() + 2
                            continue
                        if self.tolerant_enabled:
                            with self._state_lock:
                                while (item := buffer._pop(self.seq)) is not None:
                                    self.seq, data, arrival = item
                                    self.recent_bytes.append((time.monotonic(), len(data)))
                        frame = await fallback_track.recv()
                        if self.readyState != 'live':
                            raise MediaStreamError('Trilha H.264 encerrada.')
                        if self._force_fallback_idr:
                            self.on_fallback_frame()
                            self._force_fallback_idr = False
                        return self._stamp(frame, time.monotonic())
                    item = buffer._pop(self.seq)
                    if item is not None:
                        self.seq, data, arrival = item
                        if not self._compatible(data):
                            self.use_fallback('codec_incompativel', block_direct=True)
                            continue
                        with self._state_lock:
                            now = time.monotonic()
                            self.recent_bytes.append((now, len(data)))
                            age = now - arrival
                            if age >= QUEUE_DAMAGE_SECONDS and age > self.queue_age:
                                self.report_damage('fila')
                            self.queue_age = age
                        if self.fallback:
                            continue
                        diagnostics = getattr(self, 'video_diagnostics', None)
                        if diagnostics is not None:
                            diagnostics.consume((buffer, self.seq, arrival))
                        return self._stamp(av.Packet(data), arrival)
                    if buffer._needs_idr:
                        self.request_keyframe()
                    await asyncio.sleep(.004)
                raise MediaStreamError('Trilha H.264 encerrada.')

            def fps(self):
                now = time.monotonic()
                return sum(now - instant <= 3 for instant in self.sent) / 3

            @_state_locked
            def stop(self):
                self.pending_fallback = None
                self.recoverable = False
                self._reset_recovery()
                fallback_track.stop()
                super().stop()

        track = H264Track()
        with buffer._lock:
            buffer.idr_tracks.add(track)
        return track
