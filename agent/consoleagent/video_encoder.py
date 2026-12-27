"""Adaptação por sender para as implementações de vídeo do aiortc 1.17.0."""
import logging
import os
import time
import threading
import weakref
from collections import deque
from fractions import Fraction
from inspect import signature

import aiortc
import av
from aiortc.codecs import get_encoder, h264, vpx

log = logging.getLogger(__name__)


class FallbackCapacityError(RuntimeError):
    """O limite de encoders de fallback foi atingido."""


class FallbackSlots:
    """Contagem de encoders libx264 abertos após falha de hardware."""
    def __init__(self, limit):
        if type(limit) is not int or limit < 1:
            raise ValueError('Limite de fallback deve ser inteiro >= 1.')
        self.limit = limit
        self.used = 0
        self.lock = threading.RLock()

    def acquire(self):
        with self.lock:
            if self.used >= self.limit:
                log.error('Fallback libx264 recusado: limite de encoders em software atingido.')
                raise FallbackCapacityError('Capacidade de fallback libx264 esgotada.')
            self.used += 1

    def release(self):
        with self.lock:
            self.used -= 1

    def reserve(self):
        self.acquire()
        return FallbackLease(self)


class FallbackLease:
    def __init__(self, owner):
        self.owner = owner
        self.lock = threading.Lock()
        self.released = False
        self.claimant = None

    def claim(self, encoder):
        with self.lock:
            current = self.claimant() if self.claimant is not None else None
            if self.released or (current is not None and current is not encoder):
                return False
            self.claimant = weakref.ref(encoder)
            return True

    def release(self):
        with self.lock:
            if self.released:
                return
            self.released = True
            self.owner.release()


class ReservedSoftwareH264:
    """Vincula uma vaga a cada encoder software durante sua vida útil."""

    _forward_attributes = frozenset({'max_bitrate', 'session_ceiling', 'target_bitrate',
                                     '_n12_relay_original_max', '_n12_relay_original_session',
                                     'n12_preallocated_slot', 'rate_session', 'ceiling_origin',
                                     'n8_passthrough_lab_enabled', 'resource_lease'})

    def __setattr__(self, name, value):
        if name in self._forward_attributes:
            setattr(self.encoder, name, value)
        else:
            object.__setattr__(self, name, value)

    def __delattr__(self, name):
        if name in self._forward_attributes:
            delattr(self.encoder, name)
        else:
            object.__delattr__(self, name)

    def __init__(self, encoder, slots, lease=None, on_capacity=None, on_recovered=None):
        self.encoder = encoder
        self.slots = slots
        self.lock = threading.RLock()
        self.lease = None
        self._software_fallback = True
        self.on_capacity = on_capacity
        self.on_recovered = on_recovered
        self.waiting = False
        self.retry_at = 0.0
        self.closed = False
        if lease is not None and lease.claim(self):
            self.lease = lease

    def __getattr__(self, name):
        return getattr(self.encoder, name)

    @property
    def target_bitrate(self):
        return self.encoder.target_bitrate

    @target_bitrate.setter
    def target_bitrate(self, value):
        self.encoder.target_bitrate = value

    def encode(self, frame, force_keyframe=False):
        with self.lock:
            if self.closed:
                return [], 0
            if time.monotonic() < self.retry_at:
                return [], 0
            if self.lease is None or self.lease.released:
                try:
                    self.lease = self.slots.reserve()
                except FallbackCapacityError:
                    if not self.waiting and self.on_capacity is not None:
                        self.on_capacity()
                    self.waiting = True
                    self.retry_at = time.monotonic() + 0.5
                    return [], 0
                self.lease.claim(self)
            try:
                result = self.encoder.encode(frame, force_keyframe or self.waiting)
            except BaseException:
                self._reset_and_release()
                raise
            if self.waiting:
                self.waiting = False
                self.retry_at = 0.0
                if self.on_recovered is not None:
                    self.on_recovered()
            return result

    def _reset_and_release(self):
        self.encoder.reset()
        if self.lease is not None:
            self.lease.release()
            self.lease = None

    def reset(self):
        with self.lock:
            self._reset_and_release()
            self.waiting = False
            self.retry_at = 0.0

    def close_fallback(self):
        with self.lock:
            self.closed = True
            self._reset_and_release()
            self.waiting = False
            self.retry_at = 0.0

    def release_direct(self):
        self.reset()

    def pack(self, packet):
        return self.encoder.pack(packet)

    def __del__(self):
        if getattr(self, 'lease', None) is not None:
            try:
                self.close_fallback()
            except Exception:
                log.exception('Falha ao descartar encoder software; reserva preservada.')


class NVENCLevel42Disabled(ValueError):
    """Level 4.2 requires SDP and receiver validation before enabling NVENC."""


def nvenc_level(width, height, fps, bitrate):
    """H.264 Annex A frame/second and Baseline bitrate limits, up to 1080p60."""
    macroblocks = ((width + 15) // 16) * ((height + 15) // 16)
    for level, max_frame, max_second, max_bitrate in (
        ('3.1', 3600, 108000, 14_000_000),
        ('3.2', 5120, 216000, 20_000_000),
        ('4.0', 8192, 245760, 20_000_000),
        ('4.1', 8192, 245760, 50_000_000),
        ('4.2', 8704, 522240, 50_000_000),
    ):
        if macroblocks <= max_frame and macroblocks * fps <= max_second and bitrate <= max_bitrate:
            return level
    raise ValueError('Frame rate, dimensions or bitrate exceed supported NVENC H.264 levels')


class SessionBitrate:
    frame_rate_source = None   # MEL-0135: taxa real de entrada; None mantém os 30 FPS nominais do aiortc

    def __init__(self, max_kbps):
        super().__init__()
        self.max_bitrate = max(1000, int(max_kbps)) * 1000
        self.target_bitrate = 2_500_000

    def _frame_rate(self):
        """Taxa nominal do encoder: o controle de taxa gasta bitrate/taxa por quadro, então ela
        precisa ser a cadência real (30 nominal com 60 quadros/s dobra o bitrate efetivo)."""
        source = self.frame_rate_source
        try:
            return 60 if source is not None and int(source()) > 30 else h264.MAX_FRAME_RATE
        except (TypeError, ValueError):
            return h264.MAX_FRAME_RATE

    @property
    def target_bitrate(self):
        return getattr(self, self._target_slot)

    @target_bitrate.setter
    def target_bitrate(self, bitrate):
        setattr(self, self._target_slot, max(self.min_bitrate, min(bitrate, self.max_bitrate)))


class SessionH264(SessionBitrate, h264.H264Encoder):
    _target_slot = '_H264Encoder__target_bitrate'
    min_bitrate = h264.MIN_BITRATE


class SessionVP8(SessionBitrate, vpx.Vp8Encoder):
    _target_slot = '_Vp8Encoder__target_bitrate'
    min_bitrate = vpx.MIN_BITRATE


class PresetH264(SessionH264):
    profile = 'Baseline'
    level = '31'

    def __init__(self, max_kbps, preset, limit_bitrate=False):
        super().__init__(max_kbps)
        self.preset = preset
        self.limit_bitrate = limit_bitrate
        self.encoder_opens = 0
        self.encoder_recreations = 0
        self.forced_idrs = 0
        self.recreation_reasons = {}
        self._pending_recreation_reason = None

    def _open(self, frame, bitrate):
        context = av.CodecContext.create('libx264', 'w')
        context.width, context.height = frame.width, frame.height
        context.bit_rate = bitrate
        context.pix_fmt = 'yuv420p'
        context.framerate = Fraction(self._frame_rate())
        context.time_base = 1 / context.framerate
        context.profile = self.profile
        level = '32' if self._frame_rate() > 30 and self.level == '31' else self.level
        context.options = {'level': level, 'tune': 'zerolatency', 'preset': self.preset}
        if self.profile == 'Main':
            context.options['x264-params'] = 'cabac=1'  # Main real inclusive com preset ultrafast.
        elif self.profile == 'High':
            context.options['x264-params'] = 'cabac=1:8x8dct=1'
        if isinstance(self, SingleNalH264):
            params = context.options.get('x264-params', '')
            context.options['x264-params'] = ':'.join(filter(None, (params, f'slice-max-size={h264.PACKET_MAX}')))
        if self.limit_bitrate:
            context.options = {**context.options, 'maxrate': str(bitrate), 'bufsize': str(bitrate // 2)}
        context.open()
        return context

    def _reset_reason(self, frame, bitrate):
        if (frame.width, frame.height) != (self.codec.width, self.codec.height):
            return 'resolution'
        if Fraction(self._frame_rate()) != getattr(self.codec, 'framerate', Fraction(self._frame_rate())):
            return 'framerate'
        if abs(bitrate - self.codec.bit_rate) > self.codec.bit_rate / 10:
            return 'bitrate'
        return 'other'

    def _encode_frame(self, frame, force_keyframe):
        bitrate = self.target_bitrate
        if self.codec and self._needs_reset(frame, bitrate):
            self._pending_recreation_reason = self._reset_reason(frame, bitrate)
            self.reset()
        if self.codec is None:
            self.codec = self._open(frame, bitrate)
            if self.encoder_opens > 0:
                self.encoder_recreations += 1
                reason = self._pending_recreation_reason or 'other'
                self.recreation_reasons[reason] = self.recreation_reasons.get(reason, 0) + 1
            self._pending_recreation_reason = None
            self.encoder_opens += 1
            force_keyframe = True
        picture = av.video.frame.PictureType
        if frame.format.name != self.codec.pix_fmt:
            frame = frame.reformat(format=self.codec.pix_fmt)
        if force_keyframe:
            self.forced_idrs += 1
        frame.pict_type = picture.I if force_keyframe else picture.NONE
        data = b''.join(bytes(packet) for packet in self.codec.encode(frame))
        if data:
            yield from self._split_bitstream(data)


    def _needs_reset(self, frame, bitrate):
        return ((frame.width, frame.height) != (self.codec.width, self.codec.height)
                or abs(bitrate - self.codec.bit_rate) > self.codec.bit_rate / 10
                or Fraction(self._frame_rate()) != getattr(self.codec, 'framerate', Fraction(self._frame_rate())))


class SingleNalH264(PresetH264):
    """RFC 6184 modo 0: slices limitadas e um NAL por RTP, sem FU-A/STAP-A."""

    @classmethod
    def _packetize(cls, packages):
        result = []
        for nal in packages:
            if not nal or len(nal) > h264.PACKET_MAX or not 1 <= (nal[0] & 31) <= 23:
                raise ValueError('NAL incompativel com packetization-mode 0.')
            result.append(nal)
        return result


class CapacityH264(PresetH264):
    """F1.4: software por conexão, perfil/SPS, nível, cadência e teto negociados."""

    def __init__(self, max_kbps, preset, capacity):
        super().__init__(min(max_kbps, capacity.max_kbps), preset or 'medium', True)
        self.max_bitrate = max(1, min(int(max_kbps), capacity.max_kbps)) * 1000
        self.min_bitrate = 1
        self.target_bitrate = 2_500_000
        self.capacity = capacity
        self.profile, self.level = capacity.profile, str(capacity.level)

    def _frame_rate(self):
        return min(super()._frame_rate(), self.capacity.fps)


class HardwareH264(PresetH264):
    def __init__(self, max_kbps, preset, hardware, limit_bitrate=False):
        super().__init__(max_kbps, preset or 'veryfast', limit_bitrate)
        self.hardware = hardware
        self._opened_at = 0.0
        self._nvenc_slot = None
        self._nvenc_slot_borrowed = False
        self._fallback_slot = False
        self._fallback_lease = None
        self._software_fallback = False
        self._capacity_retry_at = 0.0
        self._capacity_waiting = False
        self._capacity_closed = False
        # Experimental, process opt-in; unset restores the existing p4 baseline.
        self.nvenc_preset = os.environ.get('CONSOLEAGENT_NVENC_PRESET', 'p4')
        if self.nvenc_preset not in {f'p{i}' for i in range(1, 8)}:
            log.warning('CONSOLEAGENT_NVENC_PRESET invalido; mantendo p4.')
            self.nvenc_preset = 'p4'

    def _needs_reset(self, frame, bitrate):
        if self.hardware and (frame.width, frame.height) == (self.codec.width, self.codec.height):
            if time.monotonic() - self._opened_at < 2:
                return False
        return super()._needs_reset(frame, bitrate)

    def _open(self, frame, bitrate):
        if self.hardware:
            slot = None
            if self.hardware == 'nvenc':
                from .n12_slots import NVENC_SLOTS
                slot = getattr(self, 'n12_preallocated_slot', None)
                self.n12_preallocated_slot = None
                borrowed = slot is not None and slot.claim(self)
                if not borrowed:
                    slot = NVENC_SLOTS.try_acquire(self._frame_rate())
                    if slot is not None:
                        slot.claim(self)
                if slot is None:
                    raise ValueError('Capacidade NVENC local esgotada.')
                if slot.shrink_pending and self._frame_rate() <= 30:
                    slot.resize(30)
            try:
                context = self._open_hardware(frame, bitrate)
            except BaseException:
                if slot is not None:
                    slot.release()
                raise
            if self.hardware == 'nvenc':
                self._nvenc_slot = slot
                self._nvenc_slot_borrowed = borrowed
            self._opened_at = time.monotonic()
            return context
        slots = getattr(self, 'fallback_slots', None)
        if self._software_fallback and slots is not None and not self._fallback_slot:
            try:
                slots.acquire()
            except FallbackCapacityError:
                callback = getattr(self, 'on_fallback_capacity', None)
                if callback is not None:
                    callback()
                raise
            self._fallback_slot = True
        try:
            return super()._open(frame, bitrate)
        except BaseException:
            if self._fallback_slot:
                self._fallback_slot = False
                if self._fallback_lease is not None:
                    self._fallback_lease.release()
                    self._fallback_lease = None
                else:
                    slots.release()
            raise

    def reset(self):
        super().reset()  # O contexto deve ser descartado antes de liberar o slot.
        slot, self._nvenc_slot = getattr(self, '_nvenc_slot', None), None
        if slot is not None:
            # Troca de FPS conserva o ponto: o adaptador já o redimensionou antes.
            if (self._nvenc_slot_borrowed and not slot._released
                    and self._pending_recreation_reason in ('bitrate', 'resolution', 'framerate', 'other')):
                self.n12_preallocated_slot = slot
            else:
                slot.release()
        self._nvenc_slot_borrowed = False

    def release_direct(self):
        """O vídeo voltou ao direto: fecha o encoder e devolve as vagas até a próxima recodificação."""
        self._pending_recreation_reason = 'direto'
        self.reset()
        slot, self.n12_preallocated_slot = getattr(self, 'n12_preallocated_slot', None), None
        if slot is not None:
            slot.release()
        if self._fallback_slot and self._fallback_lease is None:
            self._fallback_slot = False
            self.fallback_slots.release()

    def close_fallback(self):
        self._capacity_closed = True
        self.reset()
        slot, self.n12_preallocated_slot = getattr(self, 'n12_preallocated_slot', None), None
        if slot is not None:
            slot.release()
        if getattr(self, '_fallback_slot', False):
            self._fallback_slot = False
            if self._fallback_lease is not None:
                self._fallback_lease.release()
                self._fallback_lease = None
            else:
                self.fallback_slots.release()

    def __del__(self):
        # O aiortc descarta o encoder ao encerrar o sender, sem chamar reset.
        self.close_fallback()

    def _open_hardware(self, frame, bitrate):
        level = None
        if self.hardware == 'nvenc':
            level = nvenc_level(frame.width, frame.height, self._frame_rate(), bitrate)
            if level == '4.2':
                raise NVENCLevel42Disabled('NVENC level 4.2 disabled pending SDP and receiver validation')
        context = av.CodecContext.create(f'h264_{self.hardware}', 'w')
        context.width, context.height = frame.width, frame.height
        context.bit_rate = bitrate
        context.pix_fmt = 'nv12'
        context.framerate = Fraction(self._frame_rate())
        context.time_base = 1 / context.framerate
        fast = self._frame_rate() > 30
        context.gop_size = 60
        context.max_b_frames = 0
        rb = str(bitrate)
        if self.hardware == 'nvenc':
            context.options = {'profile': getattr(self, 'profile', 'Baseline').lower(), 'level': level, 'preset': self.nvenc_preset, 'tune': 'ull',
                               'rc': 'cbr', 'forced-idr': '1', 'zerolatency': '1',
                               'rc-lookahead': '0', 'delay': '0', 'maxrate': rb, 'bufsize': rb}
        else:
            context.options = {'profile': 'baseline', 'level': '32' if fast else '31', 'preset': 'veryfast',
                               'async_depth': '1', 'look_ahead': '0', 'forced_idr': '1',
                               'maxrate': rb, 'bufsize': rb}
        if self.limit_bitrate:
            context.options = {**context.options, 'maxrate': str(bitrate), 'bufsize': str(bitrate // 2)}
        context.open()
        return context

    def _n12_log_cpu_fallback(self):
        if not getattr(self, 'n12_enabled', False):
            return
        try:
            import psutil
            cpu = psutil.cpu_percent(interval=None)
            threshold = self.n12_cpu_limit
            if cpu >= threshold:
                log.warning('event=n12.fallback motivo=cpu_acima_limite cpu_pct=%.1f limite_pct=%.1f',
                            cpu, threshold)
                counter = getattr(self, 'n12_fallback_metric', None)
                if counter is not None:
                    counter('cpu_acima_limite')
        except Exception:
            log.warning('event=n12.fallback motivo=cpu_indisponivel')

    def _capacity_restored(self):
        if self._capacity_waiting:
            self._capacity_waiting = False
            callback = getattr(self, 'on_capacity_recovered', None)
            if callback is not None:
                callback()

    def _encode_frame(self, frame, force_keyframe):
        if self._capacity_closed or time.monotonic() < self._capacity_retry_at:
            return
        if self._capacity_waiting:
            force_keyframe = True
        try:
            yield from super()._encode_frame(frame, force_keyframe)
            self._capacity_restored()
        except FallbackCapacityError:
            self._capacity_waiting = True
            self._capacity_retry_at = time.monotonic() + 0.5
            return
        except (av.FFmpegError, ValueError) as error:
            if self.hardware is None:
                self.close_fallback()
                raise
            lease = getattr(self, 'resource_lease', None)
            if lease is not None:
                lease.software()  # #268: reservar antes de abrir fallback; falha afeta só este sender.
            log.warning('Encoder %s falhou (%s, %sx%s %sfps). Ativando fallback libx264 nesta sessão.',
                        self.hardware, type(error).__name__, frame.width, frame.height, self._frame_rate())
            self._n12_log_cpu_fallback()
            self.hardware = None
            self._software_fallback = True
            self._pending_recreation_reason = 'hardware_fallback'
            self.reset()
            try:
                yield from super()._encode_frame(frame, True)
            except FallbackCapacityError:
                self._capacity_waiting = True
                self._capacity_retry_at = time.monotonic() + 0.5
                return
            except BaseException:
                self.close_fallback()
                raise
        except BaseException:
            if self._software_fallback:
                self.close_fallback()
            raise


class CapacityNVENC(HardwareH264):
    """Encoder NVENC limitado à capacidade H.264 negociada pelo navegador."""
    def __init__(self, max_kbps, preset, capacity):
        super().__init__(min(max_kbps, capacity.max_kbps), preset, 'nvenc', True)
        self.capacity = capacity
        self.profile = capacity.profile
        self.level = str(capacity.level)
        self.max_bitrate = max(1, min(int(max_kbps), capacity.max_kbps)) * 1000
        self.min_bitrate = 1
        self.target_bitrate = 2_500_000

    def _frame_rate(self):
        return min(super()._frame_rate(), self.capacity.fps)


class MainH264(PresetH264):
    profile = 'Main'
    level = '40'


class QualityNVENC(HardwareH264):
    """#358: NVENC preferencial, perfil negociado e fallback por sender.

    Falha de hardware degrada para o encoder software existente, com log.
    Level 4.2 permanece bloqueado até
    validação de receptor; a bancada offline pode exercitar o hardware à parte.
    """
    def __init__(self, max_kbps, experiment, codec, floor_source=None, software_preset=None,
                 congestion_source=None):
        from aiortc.sdp import H264Profile, parse_h264_profile_level_id
        profile, level = parse_h264_profile_level_id(codec.parameters.get('profile-level-id',''))
        expected = {'main': H264Profile.PROFILE_MAIN, 'high': H264Profile.PROFILE_HIGH,
                    'baseline': H264Profile.PROFILE_CONSTRAINED_BASELINE}[experiment.profile]
        if profile != expected or level.value != 40:
            raise ValueError('Experimento NVENC requer perfil simetrico e level 4.0 negociado.')
        self.experiment, self.floor_source = experiment, floor_source
        self.congestion_source = congestion_source
        self.software_preset = software_preset or 'medium'
        super().__init__(max_kbps, None, 'nvenc', False)
        self.max_bitrate = min(int(max_kbps), experiment.max_kbps) * 1000
        self.session_ceiling = self.max_bitrate
        self.nvenc_preset = experiment.preset
        self._rate_changed_at = -float('inf')
        self._rate_down_since = None
        self.rate_reconfigurations = 0
        self.rate_events = deque(maxlen=64)   # F0.1: (seq, causa, anterior_bps, aplicada_bps); só leitura
        self.rate_event_seq = 0
        self.rate_session = None
        self.ceiling_origin = 'experimento'   # quem fixou o teto da sessao: painel | experimento (webrtc.py ajusta)
        self._ceiling_state = None
        self._ramp_started_at = None
        self._ramp_finished = False
        self._ramp_end_reason = None
        self._ramp_floor_ms = None
        self._ramp_congestion_windows = set()
        self._ramp_reached_90 = False
        self.ramp_reconfigurations = 0
        self.target_bitrate = 2_500_000

    def _log_ceiling(self, fps_cap):
        """#363: loga teto efetivo e quem prende o alvo (painel/experimento/ceiling()/remb/piso).
        So numeros e rotulos; sem dados pessoais. Loga na 1a vez e a cada mudanca de origem/teto."""
        raw = SessionBitrate.target_bitrate.fget(self)
        floor = self.floor_source() if self.floor_source is not None else 0
        cap_origin = 'ceiling()' if fps_cap < self.session_ceiling else self.ceiling_origin
        if floor > raw and floor >= self.max_bitrate:
            origin = 'piso'
        elif raw < self.max_bitrate:
            origin = 'remb'
        else:
            origin = cap_origin
        state = (origin, self.max_bitrate, cap_origin)
        if state != self._ceiling_state:
            self._ceiling_state = state
            log.info('quality_experiment_teto sessao_opaca=%s teto_bps=%s origem=%s origem_teto=%s alvo_bps=%s remb_bps=%s piso_bps=%s',
                     self.rate_session, self.max_bitrate, origin, cap_origin, self.target_bitrate, raw, floor)

    @property
    def target_bitrate(self):
        raw = SessionBitrate.target_bitrate.fget(self)
        floor = self.floor_source() if self.floor_source is not None else 0
        return min(self.max_bitrate, max(raw, floor))

    @target_bitrate.setter
    def target_bitrate(self, value):
        SessionBitrate.target_bitrate.fset(self, value)

    def _needs_reset(self, frame, bitrate):
        if self.hardware is None:
            return PresetH264._needs_reset(self, frame, bitrate)
        if not self.experiment.stabilize_remb:
            return super()._needs_reset(frame, bitrate)
        return ((frame.width, frame.height) != (self.codec.width, self.codec.height)
                or Fraction(self._frame_rate()) != self.codec.framerate)

    def _open_hardware(self, frame, bitrate):
        # Mantém o cálculo/rejeição de level do caminho já auditado.
        level = nvenc_level(frame.width, frame.height, self._frame_rate(), self.max_bitrate)
        if level == '4.2':
            raise NVENCLevel42Disabled('NVENC level 4.2 disabled pending SDP and receiver validation')
        if level not in ('3.1','3.2','4.0'):
            raise ValueError('Dimensoes/taxa excedem level 4.0 negociado.')
        c = av.CodecContext.create('h264_nvenc','w')
        c.width, c.height, c.pix_fmt = frame.width, frame.height, 'nv12'
        c.framerate, c.time_base = Fraction(self._frame_rate()), Fraction(1,self._frame_rate())
        c.bit_rate, c.gop_size, c.max_b_frames = bitrate, 60, 0
        c.options = {'profile': self.experiment.profile, 'level': '4.0',
                     'preset': self.experiment.preset, 'tune': 'ull', 'rc': 'cbr',
                     'coder': 'cabac' if self.experiment.profile != 'baseline' else 'cavlc',
                     'forced-idr': '1', 'zerolatency': '1', 'rc-lookahead': '0', 'delay': '0',
                     'spatial-aq': '1' if self.experiment.spatial_aq else '0', 'aq-strength': '8',
                     'maxrate': str(self.max_bitrate),
                     'bufsize': str(int(self.max_bitrate * self.experiment.vbv_seconds))}
        c.open()
        if c.options:
            raise ValueError('Opcoes NVENC nao reconhecidas no experimento.')
        self._rate_changed_at = time.monotonic()
        return c

    def _encode_frame(self, frame, force_keyframe):
        if self._capacity_closed or time.monotonic() < self._capacity_retry_at:
            return
        if self._capacity_waiting:
            force_keyframe = True
        if self.experiment.fast_ramp and self._ramp_started_at is None:
            self._ramp_started_at = time.monotonic()
        fps_cap = self.experiment.ceiling(self._frame_rate(), frame.width) * 1000
        if getattr(self, 'n8_passthrough_lab_enabled', False) is True:
            fps_cap = min(10000, self.experiment.max_kbps) * 1000
        self.max_bitrate = min(self.session_ceiling, fps_cap)
        self._log_ceiling(fps_cap)
        if self.hardware is not None and self.codec is not None and self.experiment.stabilize_remb:
            target, current = self.target_bitrate, self.codec.bit_rate
            # FFmpeg/NVENC força IDR ao reconfigurar a taxa (medido na bancada).
            # Não basta evitar reset(). O legado mantém janela de 10 s e queda
            # forte imediata; fast_start abaixo exige confirmação contínua.
            now = time.monotonic()
            if self.experiment.fast_start:
                # Dips parciais sem dano aguardam 5 s; congestionamento explícito
                # ou colapso >50% reage em 1 s. Piso saudável ainda vence REMB.
                urgent = target < current / 2 or (self.congestion_source is not None and self.congestion_source())
                down = target <= current * (.9 if urgent else .8)
                if not down:
                    self._rate_down_since = None
                elif self._rate_down_since is None:
                    self._rate_down_since = now
                delay = 1 if urgent else 5
                interval = 1 if target < current / 2 or self.rate_reconfigurations == 0 else 5
                change = (down and now - self._rate_down_since >= delay
                          and now - self._rate_changed_at >= max(delay, interval))
                congested = self.congestion_source is not None and self.congestion_source()
                change = change or (not congested and target >= current * 1.1 and now - self._rate_changed_at >= 10)
                if change and target > current:
                    target = min(target, int(current * 1.25))  # recuperar em degraus, a cada 10 s
            else:
                change = (target < current / 2 or
                          abs(target-current) >= current * .20 and now-self._rate_changed_at >= 10)
            ramp_change = False
            ramp_ended = False
            if self.experiment.fast_ramp:
                floor = self.floor_source() if self.floor_source is not None else 0
                if floor >= self.max_bitrate * .9 and self._ramp_floor_ms is None:
                    self._ramp_floor_ms = round((now - self._ramp_started_at) * 1000)
                    log.info('quality_experiment_ramp_piso tempo_ate_piso_ms=%s', self._ramp_floor_ms)
            if self.experiment.fast_ramp and not self._ramp_finished:
                # Uma única reconfiguração evita a sequência de IDRs da escada.
                # DirectFloor é a autoridade de saúde; nunca usar REMB bruto.
                congested = self.congestion_source is not None and self.congestion_source()
                # Janelas fixas de 3 s desde o primeiro quadro: um dano
                # isolado (congested <=3 s) ocupa no máximo duas janelas.
                if congested:
                    self._ramp_congestion_windows.add(int((now - self._ramp_started_at) // 3))
                if len(self._ramp_congestion_windows) >= 3:
                    self._ramp_end_reason = 'congestao_persistente'
                elif current >= self.max_bitrate * .9:
                    self._ramp_end_reason = 'alvo_90'
                elif now - self._ramp_started_at > self.experiment.fast_ramp_window_seconds:
                    self._ramp_end_reason = 'janela'
                elif not congested and floor >= self.max_bitrate * .9 and self.target_bitrate > current:
                    target = self.target_bitrate
                    change = ramp_change = True
                    self._ramp_end_reason = 'piso_valido'
                if self._ramp_end_reason is not None:
                    self._ramp_finished = ramp_ended = True
            if current > self.max_bitrate or change:
                if current > self.max_bitrate and not change:
                    cause = 'ceiling'
                elif target > current:
                    cause = 'rate_up'
                elif target < current / 2 or (self.experiment.fast_start and urgent):
                    cause = 'rate_down_urgent'
                else:
                    cause = 'rate_down'
                self.rate_event_seq += 1
                self.rate_events.append((self.rate_event_seq, cause, current, target))
                self.codec.bit_rate = target
                self._rate_changed_at = time.monotonic()
                self._rate_down_since = None
                self.rate_reconfigurations += 1
                if ramp_change:
                    self.ramp_reconfigurations += 1
                log.info('quality_experiment_rate sessao_opaca=%s anterior_bps=%s aplicada_bps=%s reconfiguracoes=%s',
                         self.rate_session,current,target,self.rate_reconfigurations)
            if ramp_ended:
                log.info('quality_experiment_ramp_fim motivo_fim=%s tempo_ate_piso_ms=%s '
                         'reconfiguracoes_rampa=%s janela_s=%s congestoes_na_rampa=%s',
                         self._ramp_end_reason, self._ramp_floor_ms,
                         self.ramp_reconfigurations, self.experiment.fast_ramp_window_seconds,
                         len(self._ramp_congestion_windows))
        try:
            yield from PresetH264._encode_frame(self, frame, force_keyframe)
            self._capacity_restored()
            if (self.experiment.fast_ramp and not self._ramp_reached_90
                    and self.codec is not None and self.codec.bit_rate >= self.max_bitrate * .9):
                self._ramp_reached_90 = True
                log.info('quality_experiment_ramp tempo_90_ms=%s teto_bps=%s aplicada_bps=%s '
                         'reconfiguracoes_rampa=%s motivo_fim=%s tempo_ate_piso_ms=%s metrica=alvo_codec',
                         round((time.monotonic() - self._ramp_started_at) * 1000),
                         self.max_bitrate, self.codec.bit_rate, self.ramp_reconfigurations,
                         self._ramp_end_reason, self._ramp_floor_ms)
        except FallbackCapacityError:
            self._capacity_waiting = True
            self._capacity_retry_at = time.monotonic() + 0.5
            return
        except NVENCLevel42Disabled:
            raise  # Não contornar limites SDP/receptor mediante fallback.
        except (av.FFmpegError,ValueError) as error:
            if self.hardware is None:
                self.close_fallback()
                raise
            lease = getattr(self, 'resource_lease', None)
            if lease is not None:
                lease.software()  # Reserva antes de abrir fallback, como HardwareH264.
            log.warning('quality_experiment_nvenc_failed sessao_opaca=%s motivo=%s acao=fallback_libx264',
                        self.rate_session,type(error).__name__)
            self._n12_log_cpu_fallback()
            self.hardware = None
            self._software_fallback = True
            self.profile = {'main':'Main','high':'High','baseline':'Baseline'}[self.experiment.profile]
            self.level, self.preset, self.limit_bitrate = '40', self.software_preset, True
            self._pending_recreation_reason = 'hardware_fallback'
            self.reset()
            try:
                yield from PresetH264._encode_frame(self, frame, True)
            except FallbackCapacityError:
                self._capacity_waiting = True
                self._capacity_retry_at = time.monotonic() + 0.5
                return
            except BaseException:
                self.close_fallback()
                raise
        except BaseException:
            if self._software_fallback:
                self.close_fallback()
            raise


def encoder_for(codec, max_kbps, *, preset=None, hardware=None, limit_bitrate=False, experimental_main=False,
                ps5_h264=False, frame_rate_source=None, quality_experiment=None, floor_source=None,
                congestion_source=None, mobile_capacity=None, mobile_nvenc=False):
    if mobile_capacity is not None:
        if (aiortc.__version__ != '1.17.0' or codec.mimeType.lower() != 'video/h264'
                or {k: str(v) for k, v in codec.parameters.items()}
                != {k: str(v) for k, v in mobile_capacity.codec.parameters.items()}):
            raise ValueError('Codec diferente da capacidade H.264 negociada.')
        encoder = (CapacityNVENC if mobile_nvenc else CapacityH264)(max_kbps, preset, mobile_capacity)
    elif quality_experiment is not None and quality_experiment.enabled:
        if aiortc.__version__ != '1.17.0' or codec.mimeType.lower() != 'video/h264':
            raise ValueError('Experimento requer H.264 e aiortc 1.17.0.')
        encoder = QualityNVENC(max_kbps, quality_experiment, codec, floor_source, preset,
                               congestion_source=congestion_source)
    else:
        encoder = _encoder_for(codec, max_kbps, preset=preset, hardware=hardware, limit_bitrate=limit_bitrate,
                               experimental_main=experimental_main, ps5_h264=ps5_h264)
    if frame_rate_source is not None and isinstance(encoder, SessionBitrate) and (mobile_capacity is not None or not ps5_h264 or quality_experiment is not None and quality_experiment.enabled):
        encoder.frame_rate_source = frame_rate_source
    return encoder


def _encoder_for(codec, max_kbps, *, preset=None, hardware=None, limit_bitrate=False, experimental_main=False, ps5_h264=False):
    if aiortc.__version__ == '1.17.0':
        if codec.mimeType.lower() == 'video/h264':
            if ps5_h264:
                from aiortc.sdp import H264Profile, parse_h264_profile_level_id
                profile, level = parse_h264_profile_level_id(codec.parameters.get('profile-level-id', '42001f'))
                encoder_type = SingleNalH264 if str(codec.parameters.get('packetization-mode', '0')) == '0' else PresetH264
                encoder = encoder_type(max_kbps, preset or 'medium', True)
                # Preserve even ceilings below the legacy 1 Mbps floor.
                encoder.max_bitrate = max(1, int(max_kbps)) * 1000
                encoder.min_bitrate = 1
                encoder.target_bitrate = 2_500_000
                encoder.profile = 'Main' if profile == H264Profile.PROFILE_MAIN else 'Baseline'
                encoder.level = str(min(40, level.value))
                return encoder
            if experimental_main and codec.parameters.get('profile-level-id') == '4d4028':
                # Fallback Main validado em software; não herdar Baseline do
                # encoder padrão nem de um encoder de hardware não auditado.
                return MainH264(max_kbps, preset or 'medium', limit_bitrate)
            encode_frame = getattr(h264.H264Encoder, '_encode_frame', None)
            if encode_frame and tuple(signature(encode_frame).parameters) == ('self', 'frame', 'force_keyframe'):
                if hardware in ('nvenc', 'qsv'):
                    return HardwareH264(max_kbps, preset, hardware, limit_bitrate)
                if preset or limit_bitrate:
                    return PresetH264(max_kbps, preset or 'medium', limit_bitrate)
            return SessionH264(max_kbps)
        if codec.mimeType.lower() == 'video/vp8':
            return SessionVP8(max_kbps)
    return get_encoder(codec)
