"""Amostragem agregada de mídia, sem SDP, endereços ou identificadores de jogador."""
import asyncio
import inspect
import json
import logging
import math
import os
import re
import time
import threading
import uuid
import weakref
from collections import deque

log = logging.getLogger(__name__)



class LoopLagProbe:
    """Uma sonda por sessão; o mesmo agendador serve desempenho e vídeo."""
    def __init__(self, loop, callback):
        self.loop, self.callback = loop, callback
        self.handle = None
        self.closed = False

    def start(self):
        self._schedule()
        return self

    def _schedule(self):
        if not self.closed:
            expected = self.loop.time() + .1
            self.handle = self.loop.call_at(expected, self._tick, expected)

    def _tick(self, expected):
        if self.closed:
            return
        try:
            self.callback(expected)
        finally:
            self._schedule()

    def cancel(self):
        self.closed = True
        if self.handle is not None:
            self.handle.cancel()


def h264_au_type(payloads):
    """I indica IDR; P indica VCL não IDR, não o slice_type do H.264."""
    found_non_idr = False
    for payload in payloads:
        if not payload:
            continue
        kind = payload[0] & 31
        if kind == 28 and len(payload) > 1:
            kinds = (payload[1] & 31,)
        elif kind == 24:
            kinds = []
            pos = 1
            while pos + 2 <= len(payload):
                size = int.from_bytes(payload[pos:pos + 2], 'big')
                pos += 2
                if size <= 0 or pos + size > len(payload):
                    break
                kinds.append(payload[pos] & 31)
                pos += size
        else:
            kinds = (kind,)
        if 5 in kinds:
            return 'I'
        found_non_idr |= 1 in kinds
    return 'P' if found_non_idr else None

def weak_owner(owner):
    """Real aiortc owners support weakref; retain compatibility with duck types."""
    try:
        return weakref.proxy(owner)
    except TypeError:
        return owner


def weak_callback(callback):
    """An installed wrapper must not own the instance of its original method."""
    if not inspect.ismethod(callback):
        return callback
    reference = weakref.WeakMethod(callback)

    def call(*args, **kwargs):
        method = reference()
        if method is None:
            raise ReferenceError('Callback owner has been released')
        return method(*args, **kwargs)

    return call


def observe_encoder_context(encoder, diagnostics, frame):
    """Observe actual context assignments, including resets inside hardware fallback."""
    if not getattr(encoder, '_diagnostic_context_observer', False):
        base = type(encoder)

        class ContextObserver(base):
            def __setattr__(self, name, value):
                try:
                    self._observe_assignment(name, value)
                except Exception:
                    log.debug('Context observation unavailable.', exc_info=True)
                super().__setattr__(name, value)

            def _observe_assignment(self, name, value):
                if name == 'hardware' and value is None and getattr(self, 'hardware', None):
                    self._diagnostic_reason = 'hardware_fallback'
                if name == 'codec' and value is not None:
                    diagnostics.increment('encoder_created_' + self._diagnostic_reason)
                    if getattr(self, '_diagnostic_created', False):
                        diagnostics.increment('encoder_recreated_' + self._diagnostic_reason)
                    self._diagnostic_created = True

        encoder.__class__ = ContextObserver
        encoder._diagnostic_context_observer = True
    context = getattr(encoder, 'codec', None)
    dimensions = (getattr(context, 'width', None), getattr(context, 'height', None))
    bitrate = getattr(context, 'bit_rate', None)
    target = getattr(encoder, 'target_bitrate', None)
    reason = 'initial' if context is None else 'other'
    if all(isinstance(v, int) for v in dimensions) and dimensions != (
            getattr(frame, 'width', None), getattr(frame, 'height', None)):
        reason = 'resolution'
    elif (isinstance(bitrate, (int, float)) and bitrate > 0
            and isinstance(target, (int, float)) and abs(target - bitrate) > bitrate / 10):
        reason = 'bitrate'
    encoder._diagnostic_reason = reason


def observe_video_transport(sender, diagnostics):
    """Transport may be shared with audio: filter RTP by this video's SSRCs."""
    transport = sender.transport
    original = weak_callback(transport._send_rtp)
    ssrcs = (sender._ssrc, getattr(sender, '_rtx_ssrc', None))

    async def send(data):
        from aiortc.rtp import is_rtcp
        video = (len(data) >= 12 and not is_rtcp(data)
                 and int.from_bytes(data[8:12], 'big') in ssrcs)
        started = time.monotonic() if video else None
        try:
            await original(data)
        except Exception:
            if video:
                diagnostics.discard('send_packet')
            raise
        if video:
            try:
                diagnostics.rtp_sent(len(data), timestamp=int.from_bytes(data[4:8], 'big'),
                                     marker=bool(data[1] & 0x80), started=started,
                                     retransmission=int.from_bytes(data[8:12], 'big') != ssrcs[0])
            except Exception:
                log.debug('Video send measurement unavailable.', exc_info=True)

    transport._send_rtp = send


class NetworkTelemetry:
    """Rede vista pelo aparelho do jogador, a partir dos relatórios RTCP do navegador. Só números agregados."""

    def __init__(self, ssrc, now=time.monotonic):
        self.ssrc, self._now = ssrc, now
        self.last_seen = now()
        self.lost_total = self.lost_reported = 0
        self._reset()

    def _reset(self):
        self.reports = self.keyframe_requests = self.nacks = self.nack_packets = 0
        self.fraction_max = self.jitter_max = self.remb_min = self.remb_last = None
        self.silence_max = 0.0

    def record(self, packet):
        from aiortc import rtp

        if not isinstance(packet, (rtp.RtcpRrPacket, rtp.RtcpSrPacket, rtp.RtcpRtpfbPacket, rtp.RtcpPsfbPacket)):
            return
        now = self._now()
        self.silence_max = max(self.silence_max, now - self.last_seen)
        self.last_seen = now
        if isinstance(packet, (rtp.RtcpRrPacket, rtp.RtcpSrPacket)):
            for report in packet.reports:
                if report.ssrc != self.ssrc:
                    continue
                self.reports += 1
                self.lost_total = report.packets_lost
                self.fraction_max = max(self.fraction_max or 0, report.fraction_lost)
                self.jitter_max = max(self.jitter_max or 0, report.jitter)
        elif isinstance(packet, rtp.RtcpRtpfbPacket):
            if packet.fmt == rtp.RTCP_RTPFB_NACK:
                self.nacks += 1
                self.nack_packets += len(packet.lost)
        elif packet.fmt in (rtp.RTCP_PSFB_PLI, rtp.RTCP_PSFB_FIR):
            self.keyframe_requests += 1
        elif packet.fmt == rtp.RTCP_PSFB_APP:
            try:
                bitrate, ssrcs = rtp.unpack_remb_fci(packet.fci)
            except ValueError:
                return
            if self.ssrc in ssrcs:
                self.remb_last = bitrate
                self.remb_min = bitrate if self.remb_min is None else min(self.remb_min, bitrate)

    def snapshot(self, rtt):
        lost = max(0, self.lost_total - self.lost_reported)
        self.lost_reported = self.lost_total
        row = {
            'rede_relatorios': self.reports,
            'rede_pacotes_perdidos': lost,
            'rede_perda_max_pct': None if self.fraction_max is None else round(self.fraction_max * 100 / 256, 1),
            'rede_jitter_max_ms': None if self.jitter_max is None else round(self.jitter_max / 90, 1),  # relógio de vídeo: 90 kHz
            'rede_rtt_ms': None if rtt is None or not self.reports else round(rtt * 1000, 1),
            'pedidos_quadro_chave': self.keyframe_requests,
            'reenvios_pedidos': self.nacks,
            'reenvios_pacotes': self.nack_packets,
            'banda_estimada_min_bps': self.remb_min,
            'banda_estimada_ultima_bps': self.remb_last,
            # maior intervalo sem nenhum relatório do aparelho (continua contando entre janelas)
            'rtcp_silencio_max_s': round(max(self.silence_max, self._now() - self.last_seen), 1),
        }
        self._reset()
        return row


def _filtered_remb(sender):
    """F0.1: REMB depois do teto/piso do encoder (alvo efetivo), sem alterá-lo. None se indisponível.

    Lê o atributo privado name-mangled do aiortc (1.17.0, mesma dependência de observe_sender).
    Qualquer falha (versão diferente, sender coletado, encoder sem a propriedade) vira None:
    telemetria nunca pode afetar o tratamento do RTCP.
    """
    try:
        encoder = getattr(sender, '_RTCRtpSender__encoder', None)
        value = getattr(encoder, 'target_bitrate', None)
        return int(value) if type(value) in (int, float) else None
    except Exception:  # noqa: BLE001 - ver docstring
        return None


def observe_network(sender, metrics):
    """Conta os relatórios antes de o aiortc tratá-los; uma falha na medição nunca interrompe o tratamento."""
    original = getattr(sender, '_handle_rtcp_packet', None)
    ssrc = getattr(sender, '_ssrc', None)
    if original is None or ssrc is None:
        log.warning('Medição de rede indisponível nesta versão do aiortc.')
        return
    original = weak_callback(original)
    sender = weak_owner(sender)
    metrics.network = NetworkTelemetry(ssrc)

    def rtt_source():
        try:
            return getattr(sender, '_RTCRtpSender__rtt', None)
        except ReferenceError:
            return None

    metrics.rtt_source = rtt_source

    async def handle(packet):
        diagnostics = getattr(metrics, 'diagnostics', None)
        remb_seen = False
        if diagnostics is not None:
            from aiortc import rtp
            if isinstance(packet, rtp.RtcpPsfbPacket) and packet.fmt == rtp.RTCP_PSFB_APP:
                try:
                    bitrate, ssrcs = rtp.unpack_remb_fci(packet.fci)
                    if ssrc in ssrcs:
                        diagnostics.remb(bitrate)
                        remb_seen = True
                except (ValueError, TypeError):
                    pass
            if isinstance(packet, (rtp.RtcpRrPacket, rtp.RtcpSrPacket)):
                for report in packet.reports:
                    if (report.ssrc == ssrc and report.dlsr
                            and getattr(sender, '_RTCRtpSender__lsr', None) == report.lsr):
                        sent = getattr(sender, '_RTCRtpSender__lsr_time', None)
                        if sent is not None:
                            now = getattr(sender, '_f12_rtt_clock', time.monotonic)
                            diagnostics.raw_rtt(now() - sent - report.dlsr / 65536)
        await original(packet)
        if remb_seen:
            try:
                diagnostics.remb_filtered(_filtered_remb(sender))
            except Exception:  # noqa: BLE001 - medição não pode afetar o vídeo
                log.debug('REMB filtrado indisponível.', exc_info=True)
        try:
            metrics.network.record(packet)
        except Exception:  # noqa: BLE001 - medição não pode afetar o vídeo
            log.debug('Relatório de rede ignorado pela medição.', exc_info=True)

    sender._handle_rtcp_packet = handle


# Chave: identificador; valor: token curto sem ponto repetido/separado (barra IPs tipo 1.2.3.4).
_FMTP_KEY = re.compile(r'[A-Za-z0-9_\-]{1,64}')
_FMTP_VALUE = re.compile(r'[A-Za-z0-9_\-]{1,64}(?:\.[A-Za-z0-9_\-]{1,16})?')


def offer_codec_summary(sdp):
    """F0.4: fmtp H.264 completos de um SDP (pt, perfil/nível, packetization, asymmetry...).

    Só parâmetros de codec com valores curtos e alfanuméricos; nunca ICE, IP, fingerprint, ids.
    """
    from aiortc.sdp import SessionDescription
    rows = []
    for media in SessionDescription.parse(sdp).media:
        if media.kind != 'video':
            continue
        for codec in media.rtp.codecs:
            if codec.mimeType.lower() != 'video/h264':
                continue
            params = {str(k): str(v) for k, v in sorted(codec.parameters.items())
                      if _FMTP_KEY.fullmatch(str(k)) and _FMTP_VALUE.fullmatch(str(v))}
            rows.append(dict(pt=codec.payloadType, **params))
    return rows[:32]


def log_offer_codecs(direction, sdp, family=None):
    """F0.4: uma linha por oferta/resposta; falha de leitura nunca afeta a negociação."""
    try:
        family = family if family in ('ios', 'android', 'desktop') else 'unknown'
        log.info('event=webrtc.codecs direcao=%s device_family=%s h264=%s', direction, family,
                 json.dumps(offer_codec_summary(sdp), separators=(',', ':')))
    except Exception:  # noqa: BLE001
        log.debug('Resumo de codecs da oferta indisponível.', exc_info=True)


def trace_enabled():
    return os.environ.get('CONTROL_TRACE_ENABLED', 'false').lower() == 'true'


class AudioTelemetry:
    """Uma janela por origem, compartilhada entre captura e consumo."""

    def __init__(self):
        self.enabled = trace_enabled()
        self._lock = threading.Lock()
        self._last = time.monotonic()
        self._discarded = self._pending = self._skipped = 0

    def record(self, *, discarded=0, pending=0, skipped=0):
        if not self.enabled:
            return
        with self._lock:
            self._discarded += discarded
            self._pending = max(self._pending, pending)
            self._skipped += skipped
            now = time.monotonic()
            if now - self._last < 10:
                return
            row = {'audio_descartado_ms': round(self._discarded * 1000, 3),
                   'audio_pendente_max_ms': round(self._pending * 1000, 3),
                   'audio_intervalos_pulados': self._skipped}
            self._last = now
            self._discarded = self._pending = self._skipped = 0
        log.info('audio_metrics %s', json.dumps(row, separators=(',', ':')))


async def report_control(trace):
    while True:
        await asyncio.sleep(10)
        row = await asyncio.to_thread(trace.summary)
        log.info('control_metrics %s', json.dumps(row, separators=(',', ':')))
        if row['expirado']:
            return


class SourceTelemetry:
    """Decoded source identity, never frame contents or rewritten PTS."""
    def __init__(self):
        self.previous = None
        self.resolution = None
        self.gap_unknown = False
        self.new = self.repeated = self.omitted = self.unknown = 0
        self.samples = deque(maxlen=900)

    def record(self, source, submitted, started, finished, returned):
        age = None
        if source is None:
            self.unknown += 1
            self.gap_unknown = True
        else:
            receiver, sequence, received = source
            if self.previous is not None and receiver is self.previous[0]:
                delta = sequence - self.previous[1]
                if delta == 0:
                    self.repeated += 1
                elif delta > 0:
                    self.new += 1
                    if not self.gap_unknown:
                        self.omitted += delta - 1
                else:
                    self.unknown += 1
            else:
                self.new += 1
            self.previous = (receiver, sequence)
            self.gap_unknown = False
            age = max(0, finished - received) * 1000
        self.samples.append((age, (started - submitted) * 1000,
                             (finished - started) * 1000, (returned - finished) * 1000))

    def snapshot(self, seconds):
        row = dict(quadros_novos=self.new, quadros_repetidos=self.repeated,
                   quadros_omitidos=self.omitted, quadros_origem_desconhecida=self.unknown,
                   origem_resolucao=self.resolution,
                   fps_novos=round(self.new / seconds, 2),
                   origem_seq=None if self.previous is None else self.previous[1])
        for i, name in enumerate(('origem_idade', 'executor_espera', 'captura', 'retorno_loop')):
            values = sorted(sample[i] for sample in self.samples if sample[i] is not None)
            row[name + '_media_ms'] = round(sum(values) / len(values), 2) if values else None
            row[name + '_max_ms'] = round(values[-1], 2) if values else None
        self.new = self.repeated = self.omitted = self.unknown = 0
        self.samples.clear()
        return row


class VideoTelemetry:
    def __init__(self):
        self.source = None
        self.network = None
        self.rtt_source = lambda: None
        self.encode_ms = deque(maxlen=900)
        self.stream_id = uuid.uuid4().hex
        self.size = [0, 0]
        self.frames = self.bytes = self.empty = 0
        self.encoder_recreations = self.encoder_recreations_total = 0
        self.forced_idrs = self.forced_idrs_total = 0
        self.recreation_reasons = {}
        self.last_report = None
        self.last_report_at = None
        self.codec = self.profile_level = self.encoder = self.preset = self.target = None
        self.limit_bitrate = False

    def record_encoder_events(self, *, recreations=0, forced_idrs=0, reasons=None):
        if recreations > 0:
            self.encoder_recreations += recreations
            self.encoder_recreations_total += recreations
        if forced_idrs > 0:
            self.forced_idrs += forced_idrs
            self.forced_idrs_total += forced_idrs
        if reasons:
            for key, count in reasons.items():
                if count > 0:
                    self.recreation_reasons[key] = self.recreation_reasons.get(key, 0) + count

    def record_encode(self, seconds, width, height):
        self.encode_ms.append(seconds * 1000)
        if self.size != [width, height]:
            self.size = [width, height]

    def record_output(self, payloads):
        if payloads:
            self.frames += 1
            self.bytes += sum(map(len, payloads))
        else:
            self.empty += 1

    def snapshot(self, seconds):
        samples = self.encode_ms
        self.encode_ms = deque(maxlen=900)
        times = sorted(samples.copy())
        row = {
            'stream_id': self.stream_id, 'codec': self.codec, 'perfil_nivel': self.profile_level,
            'encoder': self.encoder, 'preset': self.preset, 'bitrate_alvo_bps': self.target,
            'fps_enviado': round(self.frames / seconds, 2),
            'bitrate_efetivo_bps': round(self.bytes * 8 / seconds),
            'encode_media_ms': round(sum(times) / len(times), 2) if times else None,
            'encode_p95_ms': round(times[math.ceil(len(times) * .95) - 1], 2) if times else None,
            'quadros_sem_payload': self.empty, 'resolucao': self.size, 'limite_taxa': self.limit_bitrate,
            'encoder_recriacoes': self.encoder_recreations,
            'encoder_recriacoes_por_min': round(self.encoder_recreations * 60 / seconds, 2) if seconds > 0 else 0.0,
            'encoder_recriacoes_total': self.encoder_recreations_total,
            'idrs_forcados': self.forced_idrs,
            'idrs_forcados_por_min': round(self.forced_idrs * 60 / seconds, 2) if seconds > 0 else 0.0,
            'idrs_forcados_total': self.forced_idrs_total,
            'encoder_recriacoes_motivos': dict(self.recreation_reasons),
        }
        self.frames = self.bytes = self.empty = 0
        self.encoder_recreations = self.forced_idrs = 0
        self.recreation_reasons = {}
        if self.source is not None:
            row.update(self.source.snapshot(seconds))
        if self.network is not None:
            row.update(self.network.snapshot(self.rtt_source()))
        return row


def ice_route(ice):
    connection = getattr(ice, '_connection', None)
    pair = getattr(connection, '_nominated', {}).get(1)
    if pair is None:
        return None
    candidates = (pair.local_candidate, pair.remote_candidate)
    return 'turn' if any(c.type == 'relay' for c in candidates) else 'direto'


class ObservedEncoder:
    def __init__(self, encoder, metrics):
        self.encoder, self.metrics = encoder, metrics
        self.diagnostics = getattr(metrics, 'diagnostics', None)
        self.performance = getattr(metrics, 'performance', None)
        raw_rec = getattr(encoder, 'encoder_recreations', None)
        raw_idr = getattr(encoder, 'forced_idrs', None)
        self._prev_recreations = raw_rec if type(raw_rec) is int else 0
        self._prev_forced_idrs = raw_idr if type(raw_idr) is int else 0
        raw_reasons = getattr(encoder, 'recreation_reasons', None)
        self._prev_reasons = dict(raw_reasons) if isinstance(raw_reasons, dict) else {}
        ctx = getattr(encoder, 'codec', None)
        self._prev_codec_id = id(ctx) if ctx is not None else None
        self._prev_rate_seq = getattr(encoder, 'rate_event_seq', 0) if type(getattr(encoder, 'rate_event_seq', 0)) is int else 0

    def _report_reconfig_causes(self, reason_deltas):
        """F0.1: encaminha a causa de cada reconfiguração ao diagnóstico (só leitura)."""
        if self.diagnostics is None or not hasattr(self.diagnostics, 'reconfig'):
            return
        for cause, count in reason_deltas.items():
            for _ in range(count):
                self.diagnostics.reconfig(cause)
        events = getattr(self.encoder, 'rate_events', None)
        seq = getattr(self.encoder, 'rate_event_seq', None)
        if events is not None and type(seq) is int and seq > self._prev_rate_seq:
            for number, cause, previous, applied in list(events):
                if number > self._prev_rate_seq:
                    self.diagnostics.reconfig(cause, previous, applied)
            self._prev_rate_seq = seq

    def __getattr__(self, name):
        return getattr(self.encoder, name)

    @property
    def target_bitrate(self):
        return self.encoder.target_bitrate

    @target_bitrate.setter
    def target_bitrate(self, value):
        self.encoder.target_bitrate = value

    def encode(self, frame, force_keyframe=False):
        if self.diagnostics is not None:
            try:
                observe_encoder_context(self.encoder, self.diagnostics, frame)
            except Exception:
                log.debug('Context observation unavailable.', exc_info=True)
        start = time.perf_counter()
        cpu_start = time.thread_time() if self.performance is not None else None
        answer = self.encoder.encode(frame, force_keyframe)
        elapsed = time.perf_counter() - start
        try:
            if self.performance is not None:
                self.performance.encoded(elapsed, time.thread_time() - cpu_start,
                                         getattr(getattr(self.encoder, 'codec', None), 'thread_count', None))
            self.metrics.record_encode(elapsed, frame.width, frame.height)
            if self.diagnostics is not None:
                self.diagnostics.timing('encode', elapsed)
                self.diagnostics.generated_keyframe(answer[0], self.metrics.codec)
            context = getattr(self.encoder, 'codec', None)
            self._sync_encoder_counters(context, force_keyframe)
            self.metrics.encoder = context.name if context else type(self.encoder).__name__
            if self.diagnostics is not None:
                self.diagnostics.encoder(self.metrics.encoder)
            self.metrics.target = getattr(self.encoder, 'target_bitrate', None)
            if self.metrics.encoder == 'libx264':
                self.metrics.preset = getattr(self.encoder, 'preset', 'medium')
            self.metrics.limit_bitrate = bool(self.metrics.encoder == 'libx264' and getattr(self.encoder, 'limit_bitrate', False))
        except Exception:
            log.debug('Encoder measurement unavailable.', exc_info=True)
        return answer

    def _sync_encoder_counters(self, context, force_keyframe):
        raw_rec = getattr(self.encoder, 'encoder_recreations', None)
        raw_idr = getattr(self.encoder, 'forced_idrs', None)
        has_native_counters = type(raw_rec) is int and type(raw_idr) is int
        if has_native_counters:
            d_rec = max(0, raw_rec - self._prev_recreations)
            d_idr = max(0, raw_idr - self._prev_forced_idrs)
            self._prev_recreations = raw_rec
            self._prev_forced_idrs = raw_idr
            reason_deltas = {}
            raw_reasons = getattr(self.encoder, 'recreation_reasons', None)
            if isinstance(raw_reasons, dict):
                for key, val in raw_reasons.items():
                    if type(val) is int:
                        delta = max(0, val - int(self._prev_reasons.get(key, 0)))
                        if delta > 0:
                            reason_deltas[key] = delta
                self._prev_reasons = {k: v for k, v in raw_reasons.items() if type(v) is int}
            if d_rec or d_idr or reason_deltas:
                self.metrics.record_encoder_events(recreations=d_rec, forced_idrs=d_idr, reasons=reason_deltas)
            self._report_reconfig_causes(reason_deltas)
        else:
            d_rec = 0
            d_idr = 1 if force_keyframe else 0
            ctx_id = id(context) if context is not None else None
            if ctx_id is not None:
                if self._prev_codec_id is not None and ctx_id != self._prev_codec_id:
                    d_rec = 1
                    d_idr = max(d_idr, 1)
                self._prev_codec_id = ctx_id
            if d_rec or d_idr:
                self.metrics.record_encoder_events(
                    recreations=d_rec, forced_idrs=d_idr,
                    reasons={'other': d_rec} if d_rec else None,
                )

    def pack(self, packet):
        try:
            if self.diagnostics is not None:
                self.diagnostics.encoder('passthrough')
            self.metrics.encoder = 'passthrough'
        except Exception:
            log.debug('Packet measurement unavailable.', exc_info=True)
        return self.encoder.pack(packet)


def observe_sender(sender, metrics, encoder_factory=None):
    """Instala observação apenas neste sender, preservando a rotina RTP da biblioteca."""
    import aiortc
    from aiortc.codecs import get_encoder

    original = getattr(sender, '_next_encoded_frame', None)
    slot = '_RTCRtpSender__encoder'
    if (aiortc.__version__ != '1.17.0' or original is None or not hasattr(sender, slot)
            or tuple(inspect.signature(original).parameters) != ('codec', 'track')):
        log.warning('Instrumentação de vídeo indisponível nesta versão do aiortc.')
        return False
    original = weak_callback(original)

    async def next_frame(codec, track):
        if getattr(sender, slot) is None:
            configure = getattr(track, 'configure_codec', None)
            if configure is not None:
                configure(codec)
            metrics.codec = codec.mimeType
            metrics.profile_level = codec.parameters.get('profile-level-id')
            encoder = (encoder_factory or get_encoder)(codec)
            setattr(sender, slot, ObservedEncoder(encoder, metrics))
        result = await original(codec, track)
        if getattr(metrics, 'diagnostics', None) is not None and result is None:
            metrics.diagnostics.discard('send')
        diagnostics = getattr(metrics, 'diagnostics', None)
        if result is not None and getattr(diagnostics, '_measure_collection', False):
            try:
                kind = h264_au_type(result.payloads) if str(codec.mimeType).lower() == 'video/h264' else None
                diagnostics.set_rtp_au_type(kind)
            except Exception:
                log.debug('AU classification unavailable.', exc_info=True)
        metrics.record_output(result.payloads if result else ())
        return result

    sender._next_encoded_frame = next_frame
    observe_network(sender, metrics)
    if getattr(metrics, 'diagnostics', None) is not None:
        observe_video_transport(sender, metrics.diagnostics)
    sender = weak_owner(sender)
    return True


async def report_video(metrics, sender, link, family, console_id=None, console_name=None):
    start = time.monotonic()
    previous_receiver = getattr(link, 'receiver', None)
    previous_frames = getattr(previous_receiver, 'video_access_units', 0)
    while True:
        await asyncio.sleep(10)
        now = time.monotonic()
        diagnostics = getattr(metrics, 'diagnostics', None)
        block_started = now if getattr(diagnostics, '_measure_collection', False) else None
        elapsed, start = now - start, now
        receiver = getattr(link, 'receiver', None)
        frames = getattr(receiver, 'video_access_units', 0)
        decoder = getattr(receiver, 'video_decoder', None)
        row = metrics.snapshot(elapsed)
        row.update(
            console_id=console_id, console_nome=console_name,
            aparelho=family,
            decoder=getattr(decoder, 'name', None),
            ctr_nativo=bool(getattr(receiver, 'native_ctr', False)),
            fps_recebido=round((frames - previous_frames) / elapsed, 2)
            if receiver is not None and receiver is previous_receiver else None,
            rota_ice=ice_route(sender.transport.transport),
        )
        previous_receiver, previous_frames = receiver, frames
        performance = getattr(metrics, 'performance', None)
        if performance is not None:
            performance.safe('video_report', row)
            await performance.network_sample()
        metrics.last_report = dict(row)
        metrics.last_report_at = time.time()
        log.info('video_metrics %s', json.dumps(row, separators=(',', ':')))
        if block_started is not None:
            diagnostics.periodic_block('video_metrics', block_started, time.monotonic())


class VideoDiagnostics:
    """Opt-in video-only window. Fixed storage; no source identifiers in output.

    Percentiles use the latest 900 calls, nearest rank. None means no observation
    in this window. Frame discards count latest-frame overwrites before consumption.
    AU complete includes successful FEC; incomplete means flushed without delivery.
    FEC counters count decode attempts, not recovered fragments. Pending incomplete
    AUs and wholly absent AUs cannot be inferred before the existing flush policy.
    Decode includes the receiver's existing format conversion. Scale covers output
    resize (or RGB preparation); encode covers the existing encoder call.
    """
    _counts = ('au_complete', 'au_incomplete', 'fec_attempts', 'fec_recovered',
               'fec_failed', 'frames_new', 'frames_repeated', 'frames_discarded')
    _reconfig_causes = frozenset(('rate_down', 'rate_down_urgent', 'rate_up', 'ceiling', 'resolution',
                                  'framerate', 'bitrate', 'hardware_fallback', 'other'))
    _floor_reasons = frozenset(('route', 'no_rr', 'no_rtt', 'rtt_high', 'rtt_rise', 'loss', 'recovering', 'other'))
    _fallbacks = frozenset(('sem_buffer', 'codec_origem', 'observador_indisponivel',
                           'sem_profile', 'codec_negociado', 'perfil_nivel', 'banda', 'prazo'))

    def __init__(self, *, udp_host=False):
        self.peer_queue_snapshot = None
        self._measure_collection = udp_host is True
        self._udp_host = None
        if udp_host:
            from .udp_diagnostics import UdpHostDiagnostics
            self._udp_host = UdpHostDiagnostics()
        self._lock = threading.Lock()
        self._pending = False
        self._previous = None
        self._bursts = [deque(), deque(), deque()]
        self._burst_sums = [0, 0, 0]
        self._rtp_last_at = None
        self._rtp_frame = None
        self._rtp_au_type = None
        self._perf_collection_active = False
        self._perf_collection_gap = None
        self._last_source_idr_at = None
        self._remb_previous = None
        # F0 (só observação): série 1 Hz e contadores por segundo sobrevivem à janela de 10 s.
        self._series = deque(maxlen=60)
        self._series_second = None
        self._series_sent_bytes = 0
        self._series_sent_20ms_max = 0
        self._series_remb = (None, None)
        self._series_target = None
        self._source_second = None
        self._source_per_second = deque(maxlen=60)
        self._source_sizes = (0, 0)       # (último tamanho IDR, último tamanho P)
        self._last_source_size = None
        self._reset()

    def _reset(self):
        self._source_started = time.monotonic()
        self._source_bytes = self._source_frames = 0
        self._source_key_bytes = self._source_keys = 0
        self._rtp_gap_max = None
        self._rtp_gap_max_at = None
        self._rtp_gap_max_au_type = None
        self._loop_delays_over_50 = []
        self._loop_delay_overflow = 0
        self._source_idrs = []
        self._source_idr_overflow = 0
        self._loop_delay_max = None
        self._loop_delay_max_at = None
        self._periodic_blocks = []
        self._extra = {}
        self._burst_max = [0, 0, 0]
        self._burst_packet_max = [0, 0, 0]
        self._rtp_frames = deque(maxlen=900)
        self._remb_events = deque(maxlen=900)
        self._queue_events = deque(maxlen=900)
        self._values = dict.fromkeys(self._counts)
        self._times = {name: deque(maxlen=900) for name in ('decode', 'scale', 'encode', 'queue_age', 'rtp_gap', 'rtp_frame_send')}
        self._metadata = dict.fromkeys(('fallback', 'source_codec', 'source_size',
                                        'source_profile', 'source_level', 'source_color', 'encoder'))

    def _group(self, names):
        for name in names:
            if self._values[name] is None:
                self._values[name] = 0

    def au(self, complete):
        with self._lock:
            self._group(self._counts[:5])
            self._values['au_complete' if complete else 'au_incomplete'] += 1

    def received(self, size):
        """Delivered compressed AU bytes, excluding transport/FEC/padding overhead.

        Counts arrivals even when decoding fails; no payload is retained or scanned.
        Rates use the reporting window, including idle time, not the output clock.
        """
        if type(size) is not int or size <= 0:
            return
        with self._lock:
            self._source_bytes += size
            self._source_frames += 1
            second = int(time.monotonic())
            if not self._source_per_second or self._source_per_second[-1]['at_s'] != second:
                self._source_per_second.append(dict(at_s=second, bytes=0, frames=0, key_bytes=0, key_frames=0,
                                                    max_au_bytes=0))
            row = self._source_per_second[-1]
            row['bytes'] += size
            row['frames'] += 1
            row['max_au_bytes'] = max(row['max_au_bytes'], size)

    def source_keyframe(self, size):
        """Compressed size of an AU identified as a keyframe by the decoder."""
        if type(size) is not int or size <= 0:
            return
        with self._lock:
            self._source_key_bytes += size
            self._source_keys += 1
            # F0.2: o IDR já entrou em received() como AU genérica; P = total - IDR (ver snapshot).
            if self._source_per_second:
                row = self._source_per_second[-1]
                row['key_bytes'] += size
                row['key_frames'] += 1

    def fec(self, outcome):
        if outcome not in ('attempts', 'recovered', 'failed'):
            return
        with self._lock:
            self._group(self._counts[2:5])
            self._values['fec_' + outcome] += 1

    def produced(self, source):
        with self._lock:
            self._group(('frames_discarded',))
            self._values['frames_discarded'] += int(bool(self._pending))
            if self._pending:
                self._extra['discard_relay'] = self._extra.get('discard_relay', 0) + 1
            self._pending = source

    def increment(self, name):
        with self._lock:
            self._extra[name] = self._extra.get(name, 0) + 1

    def discard(self, stage):
        self.increment('discard_' + stage)

    def begin_perf_collection(self):
        if self._measure_collection:
            with self._lock:
                self._perf_collection_active = True
                self._perf_collection_gap = None

    def finish_perf_collection(self):
        if not self._measure_collection:
            return None
        with self._lock:
            self._perf_collection_active = False
            return self._perf_collection_gap

    def periodic_block(self, name, started, ended):
        """Tempos monotônicos agregados; medição somente com diagnóstico ativo."""
        if not self._measure_collection or name not in ('video_metrics', 'video_diagnostics', 'perf_summary'):
            return
        with self._lock:
            if len(self._periodic_blocks) < 32:
                self._periodic_blocks.append(dict(name=name, start_s=started, end_s=ended,
                                                  duration_ms=round(max(0, ended - started) * 1000, 3)))

    def source_idr(self, now, size):
        if not self._measure_collection:
            return
        with self._lock:
            interval = None if self._last_source_idr_at is None else max(0, now - self._last_source_idr_at)
            self._last_source_idr_at = now
            if len(self._source_idrs) < 256:
                self._source_idrs.append(dict(at_s=now, size_bytes=size,
                                              interval_ms=None if interval is None else round(interval * 1000, 3)))
            else:
                self._source_idr_overflow += 1

    def set_rtp_au_type(self, kind):
        if self._measure_collection:
            with self._lock:
                self._rtp_au_type = kind if kind in ('I', 'P') else None

    def loop_delay(self, now, delay):
        if not self._measure_collection:
            return
        with self._lock:
            if delay > .050:
                if len(self._loop_delays_over_50) < 256:
                    self._loop_delays_over_50.append(dict(at_s=now, delay_ms=round(delay * 1000, 3)))
                else:
                    self._loop_delay_overflow += 1
            if self._loop_delay_max is None or delay > self._loop_delay_max:
                self._loop_delay_max, self._loop_delay_max_at = delay, now

    def raw_rtt(self, seconds):
        with self._lock:
            self._extra['rtt_raw_last_ms'] = seconds * 1000
            if seconds < 0:
                self._extra['rtt_invalid_raw_last_ms'] = seconds * 1000
                self._extra['rtt_invalid_negative'] = self._extra.get('rtt_invalid_negative', 0) + 1

    def rtp_sent(self, size, *, timestamp=None, marker=False, started=None, retransmission=False):
        """Successful video RTP sends (including RTX); frames exclude retransmissions.

        Frame duration includes awaits in the transport, from the first packet's
        call to the marker packet's completion. All instants use monotonic seconds.
        Sliding byte/packet windows retain at most 100 ms; samples retain 900 rows.
        """
        now = time.monotonic()
        clock = time.monotonic_ns()
        with self._lock:
            gap = None if self._rtp_last_at is None else max(0, now - self._rtp_last_at) * 1000
            if gap is not None:
                self._times['rtp_gap'].append(gap)
                if self._measure_collection and self._perf_collection_active:
                    if self._perf_collection_gap is None or gap > self._perf_collection_gap['gap_ms']:
                        self._perf_collection_gap = dict(gap_ms=round(gap, 3), at_s=now)
                if self._measure_collection and (self._rtp_gap_max is None or gap > self._rtp_gap_max):
                    self._rtp_gap_max, self._rtp_gap_max_at = gap, now
                    self._rtp_gap_max_au_type = None if retransmission else self._rtp_au_type
            self._rtp_last_at = now
            self._series_sent_bytes += size
            for i, window in enumerate((5_000_000, 20_000_000, 100_000_000)):
                queue = self._bursts[i]
                while queue and queue[0][0] <= clock - window:
                    self._burst_sums[i] -= queue.popleft()[1]
                queue.append((clock, size))
                self._burst_sums[i] += size
                self._burst_max[i] = max(self._burst_max[i], self._burst_sums[i])
                self._burst_packet_max[i] = max(self._burst_packet_max[i], len(queue))
                if i == 1:
                    self._series_sent_20ms_max = max(self._series_sent_20ms_max, self._burst_sums[1])
            if timestamp is not None and not retransmission:
                if self._rtp_frame is None or self._rtp_frame[0] != timestamp:
                    if self._rtp_frame is not None:
                        self._extra['rtp_frames_unfinished'] = self._extra.get('rtp_frames_unfinished', 0) + 1
                    self._rtp_frame = [timestamp, now if started is None else started, 0, 0, None, 0.0, 0.0, 0]
                frame = self._rtp_frame
                frame[2] += 1
                frame[3] += size
                if gap is not None:
                    frame[4] = gap if frame[4] is None else min(frame[4], gap)
                    frame[5] = max(frame[5], gap)
                    frame[6] += gap
                    frame[7] += 1
                if marker:
                    duration = max(0, now - frame[1]) * 1000
                    self._times['rtp_frame_send'].append(duration)
                    if len(self._rtp_frames) == self._rtp_frames.maxlen:
                        self._extra['rtp_frames_overflow'] = self._extra.get('rtp_frames_overflow', 0) + 1
                    self._rtp_frames.append(dict(start_s=frame[1], end_s=now,
                                                 duration_ms=round(duration, 3), packets=frame[2], bytes=frame[3],
                                                 gap_min_ms=frame[4], gap_max_ms=frame[5] if frame[7] else None,
                                                 gap_mean_ms=frame[6] / frame[7] if frame[7] else None))
                    self._rtp_frame = None

    def remb_filtered(self, filtered):
        """F0.1: alvo do encoder logo após o aiortc aplicar o REMB (já com teto/piso)."""
        if filtered is None:
            return
        with self._lock:
            self._series_remb = (self._series_remb[0], filtered)
            self._series_target = filtered
            if self._remb_events:
                self._remb_events[-1]['bps_filtered'] = filtered

    def remb(self, bitrate, filtered=None):
        """Each REMB at receipt, with source rate over the current source window.

        A sharp drop means <=70% of the preceding REMB, even across windows.
        This is observation only: no encoder target or fallback policy is changed.
        """
        now = time.monotonic()
        with self._lock:
            elapsed = now - self._source_started
            source = round(self._source_bytes * 8 / elapsed) if self._source_frames and elapsed > 0 else None
            self._series_remb = (bitrate, filtered)
            event = dict(at_s=now, bps=bitrate, bps_filtered=filtered, source_bps=source,
                         source_window_start_s=self._source_started,
                         rtp_last_at_s=self._rtp_last_at)
            for i, ms in enumerate((5, 20, 100)):
                cutoff = round(now * 1e9) - ms * 1_000_000
                recent = [size for clock, size in self._bursts[i] if clock > cutoff]
                event[f'rtp_bytes_{ms}ms'] = sum(recent)
                event[f'rtp_packets_{ms}ms'] = len(recent)
            if len(self._remb_events) == self._remb_events.maxlen:
                self._extra['remb_events_overflow'] = self._extra.get('remb_events_overflow', 0) + 1
            self._remb_events.append(event)
            previous, self._remb_previous = self._remb_previous, bitrate
        if previous is not None and previous > 0 and bitrate <= previous * .7:
            log.info('video_remb_drop %s', json.dumps(dict(event, previous_bps=previous), separators=(',', ':')))

    def target_filtered(self, bitrate):
        """F0.1: alvo efetivo do encoder depois de teto/piso/filtro (último valor visto)."""
        with self._lock:
            self._series_target = bitrate

    def reconfig(self, cause, previous_bps=None, applied_bps=None):
        """F0.1: causa de cada reconfiguração de taxa/encoder (rótulos fixos, só números)."""
        with self._lock:
            key = 'reconfig_' + (cause if cause in self._reconfig_causes else 'other')
            self._extra[key] = self._extra.get(key, 0) + 1
            events = self._extra.setdefault('reconfig_events', [])
            if len(events) < 64:
                events.append(dict(at_s=time.monotonic(), cause=cause if cause in self._reconfig_causes else 'other',
                                   previous_bps=previous_bps, applied_bps=applied_bps))

    def floor_zero(self, reason):
        """F0.1: motivo de o piso direto valer 0 (contagem por motivo + último)."""
        with self._lock:
            key = 'floor_zero_' + (reason if reason in self._floor_reasons else 'other')
            self._extra[key] = self._extra.get(key, 0) + 1
            self._extra['floor_zero_last'] = reason if reason in self._floor_reasons else 'other'

    def series_tick(self):
        """Chamado a 1 Hz: REMB bruto/filtrado, alvo, efetivo (bps) e maior rajada de 20 ms."""
        with self._lock:
            now = time.monotonic()
            raw, filtered = self._series_remb
            self._series.append(dict(
                at_s=round(now, 3), remb_raw_bps=raw, remb_filtered_bps=filtered,
                target_bps=self._series_target, effective_bps=self._series_sent_bytes * 8,
                bytes_20ms_max=self._series_sent_20ms_max))
            self._series_sent_bytes = 0
            self._series_sent_20ms_max = 0

    def source_origin(self, *, width=None, height=None, profile=None, level=None, reorder=None):
        """F0.2: SPS/origem. Só números e rótulos conhecidos; conta mudança de resolução."""
        with self._lock:
            if width is not None and height is not None:
                size = (int(width), int(height))
                if self._last_source_size is not None and size != self._last_source_size:
                    self._extra['source_resolution_changes'] = self._extra.get('source_resolution_changes', 0) + 1
                    self._extra['source_resolution_previous'] = list(self._last_source_size)
                self._last_source_size = size
            if reorder is not None and type(reorder) is int and 0 <= reorder <= 16:
                self._extra['source_reorder'] = reorder

    def requested_bitrate(self, kbps):
        """F0.2: pedido enviado ao PS5 (bwKbpsSent), para cruzar com o recebido."""
        if type(kbps) is int and kbps >= 0:
            with self._lock:
                self._extra['source_bw_kbps_sent'] = kbps

    def generated_keyframe(self, payloads, codec):
        key = False
        if payloads and codec and codec.lower() == 'video/vp8':
            from aiortc.codecs.vpx import VpxPayloadDescriptor
            _, data = VpxPayloadDescriptor.parse(payloads[0])
            key = bool(data) and not data[0] & 1
        elif codec and codec.lower() == 'video/h264':
            for payload in payloads:
                if not payload:
                    continue
                kind = payload[0] & 31
                if kind == 5 or (kind == 28 and len(payload) > 1 and payload[1] & 31 == 5):
                    key = True
                    break
                if kind == 24:
                    pos = 1
                    while pos + 2 < len(payload):
                        size = int.from_bytes(payload[pos:pos + 2], 'big')
                        pos += 2
                        if size and payload[pos] & 31 == 5:
                            key = True
                        pos += max(size, 1)
        if key:
            self.increment('encoder_keyframes_generated')

    def consume(self, source):
        if source is None:
            return
        current = source[:2]
        with self._lock:
            self._group(('frames_new', 'frames_repeated'))
            self._values['frames_repeated' if current == self._previous else 'frames_new'] += 1
            self._previous = current
            if current == self._pending:
                self._pending = False
            if len(source) >= 3:
                age = time.monotonic() - source[2]
                if math.isfinite(age) and age >= 0:
                    self._times['queue_age'].append(age * 1000)
                    if len(self._queue_events) == self._queue_events.maxlen:
                        self._extra['queue_events_overflow'] = self._extra.get('queue_events_overflow', 0) + 1
                    self._queue_events.append(dict(at_s=time.monotonic(), age_ms=round(age * 1000, 3)))

    def timing(self, stage, seconds):
        if stage not in self._times or not math.isfinite(seconds) or seconds < 0:
            return
        with self._lock:
            self._times[stage].append(seconds * 1000)

    def fallback(self, cause):
        with self._lock:
            self._metadata['fallback'] = cause if cause in self._fallbacks else 'unavailable'

    def encoder(self, name):
        with self._lock:
            self._metadata['encoder'] = name if name in (
                'libx264', 'libvpx', 'h264_nvenc', 'h264_qsv', 'passthrough') else None

    def format(self, decoder, frame):
        # Only known codec/profile labels and numeric declared metadata cross this boundary.
        codec = getattr(decoder, 'name', None)
        profile = getattr(decoder, 'profile', None)
        level = getattr(decoder, 'level', None)
        color = {}
        for field, unspecified in (('colorspace', 2), ('color_range', 0),
                                   ('color_primaries', 2), ('color_trc', 2)):
            value = getattr(frame, field, None)
            if isinstance(value, int) and value != unspecified and 0 <= value <= 255:
                color[field] = int(value)
        with self._lock:
            self._metadata.update(source_codec=codec if codec in ('h264', 'hevc', 'vp8') else None,
                source_size=[int(frame.width), int(frame.height)],
                source_profile=profile if profile in ('Baseline', 'Constrained Baseline', 'Main',
                    'High', 'High 10', 'Main 10', 'Main Still Picture') else None,
                source_level=level if type(level) is int and 0 <= level <= 255 else None,
                source_color=color or None)
        try:
            self.source_origin(width=frame.width, height=frame.height,
                               reorder=getattr(decoder, 'has_b_frames', None))
        except Exception:  # noqa: BLE001 - medição não afeta o vídeo
            log.debug('Origem do PS5 indisponível para a medição.', exc_info=True)

    def snapshot(self):
        snapshot_started = time.perf_counter() if self._measure_collection else None
        with self._lock:
            row = dict(self._values, **self._metadata)
            row.update(self._extra)
            if self._measure_collection:
                row['rtp_gap_max_ms'] = round(self._rtp_gap_max, 3) if self._rtp_gap_max is not None else None
                row['rtp_gap_max_at_s'] = self._rtp_gap_max_at
                row['rtp_gap_max_au_type'] = self._rtp_gap_max_au_type
                row['source_idrs'] = list(self._source_idrs)
                row['source_idr_overflow'] = self._source_idr_overflow
                row['loop_stalls_gt50ms_n'] = len(self._loop_delays_over_50) + self._loop_delay_overflow
                row['loop_stalls_gt50ms'] = list(self._loop_delays_over_50)
                row['loop_stalls_overflow'] = self._loop_delay_overflow
                row['loop_delay_max_ms'] = round(self._loop_delay_max * 1000, 3) if self._loop_delay_max is not None else None
                row['loop_delay_max_at_s'] = self._loop_delay_max_at
                row['periodic_blocks'] = list(self._periodic_blocks)
            if any(self._burst_max):
                row.update({f'rtp_burst_max_bytes_{ms}ms': self._burst_max[i]
                            for i, ms in enumerate((5, 20, 100))})
                row.update({f'rtp_burst_max_packets_{ms}ms': self._burst_packet_max[i]
                            for i, ms in enumerate((5, 20, 100))})
            now = time.monotonic()
            if self._remb_events or self._rtp_frames or self._queue_events or any(self._burst_max) or self._source_frames:
                row.update(window_start_s=self._source_started, window_end_s=now)
            if self._remb_events:
                row['remb_events'] = list(self._remb_events)
            if self._rtp_frames:
                row['rtp_frames'] = list(self._rtp_frames)
            if self._queue_events:
                row['queue_events'] = list(self._queue_events)
            if self._series:
                row['series_1hz'] = list(self._series)
                self._series.clear()
            if self._source_per_second:
                row['source_per_second'] = list(self._source_per_second)
                self._source_per_second.clear()
            p_frames = self._source_frames - self._source_keys
            row['source_p_mean_bytes'] = (round((self._source_bytes - self._source_key_bytes) / p_frames, 2)
                                          if p_frames > 0 else None)
            elapsed = now - self._source_started
            measured = self._source_frames > 0 and elapsed > 0
            row.update(
                source_bitrate_bps=round(self._source_bytes * 8 / elapsed) if measured else None,
                source_fps=round(self._source_frames / elapsed, 2) if measured else None,
                source_keyframe_mean_bytes=(round(self._source_key_bytes / self._source_keys, 2)
                                           if self._source_keys else None))
            samples = self._times
            self._reset()
        for stage, values in samples.items():
            ordered = sorted(values)
            for percentile in (50, 95):
                row[f'{stage}_p{percentile}_ms'] = (
                    round(ordered[math.ceil(len(ordered) * percentile / 100) - 1], 3)
                    if ordered else None)
        if self._udp_host is not None:
            row['udp_host'] = self._udp_host.snapshot()
        if self.peer_queue_snapshot is not None:
            try:
                peer_queue = self.peer_queue_snapshot()
                if peer_queue is not None:
                    row['peer_queue'] = peer_queue
            except Exception:
                row['peer_queue'] = dict(status='unavailable')
        if snapshot_started is not None:
            row['collector_snapshot_ms'] = round((time.perf_counter() - snapshot_started) * 1000, 3)
        return row


def summarize_video_diagnostics(row):
    """Keep the periodic log compact: 100 ms bins, with every REMB unchanged.

    Individual frames still feed percentiles; numeric bins preserve their timing
    alongside REMB receipt instants without logging a line per frame or packet.
    """
    row = dict(row)
    for key, clock, fields in (
            ('rtp_frames', 'start_s', ('duration_ms', 'packets', 'bytes', 'gap_max_ms')),
            ('queue_events', 'at_s', ('age_ms',))):
        events = row.pop(key, ())
        bins = {}
        for event in events:
            bucket = math.floor(event[clock] * 10) / 10
            bins.setdefault(bucket, []).append(event)
        if bins:
            summary = []
            for bucket, events in bins.items():
                item = dict(at_s=bucket, count=len(events))
                for field in fields:
                    values = [e[field] for e in events if e.get(field) is not None]
                    if values:
                        item[field + '_max'] = round(max(values), 3)
                        item[field + '_mean'] = round(sum(values) / len(values), 3)
                summary.append(item)
            row[key + '_100ms'] = summary
    return row


async def report_video_series(metrics):
    """F0.1: amostra 1 Hz (REMB bruto/filtrado, alvo, efetivo); entra no log de 10 s."""
    while True:
        await asyncio.sleep(1)
        diagnostics = getattr(metrics, 'diagnostics', None)
        if diagnostics is None:
            return
        try:
            diagnostics.target_filtered(getattr(metrics, 'target', None))
            diagnostics.series_tick()
        except Exception:  # noqa: BLE001
            log.debug('Série 1 Hz indisponível.', exc_info=True)


async def report_video_diagnostics(metrics):
    while True:
        await asyncio.sleep(10)
        started = time.monotonic() if metrics._measure_collection else None
        row = summarize_video_diagnostics(metrics.snapshot())
        log.info('video_diagnostics %s', serialize_video_diagnostics(row, measure=metrics._measure_collection))
        if started is not None:
            metrics.periodic_block('video_diagnostics', started, time.monotonic())


def serialize_video_diagnostics(row, *, measure=False):
    """Time one JSON pass; append its duration without serializing the whole row again."""
    started = time.perf_counter() if measure else None
    encoded = json.dumps(row, separators=(',', ':'))
    if started is not None:
        duration = round((time.perf_counter() - started) * 1000, 3)
        row['collector_serialization_ms'] = duration
        encoded = encoded[:-1] + (',' if len(encoded) > 2 else '') + f'"collector_serialization_ms":{duration}' + '}'
    return encoded
