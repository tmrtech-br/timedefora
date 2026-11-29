"""Amostragem agregada de mídia, sem SDP, endereços ou identificadores de jogador."""
import asyncio
import inspect
import json
import logging
import math
import time
import uuid
from collections import deque

log = logging.getLogger(__name__)


class VideoTelemetry:
    def __init__(self):
        self.encode_ms = deque(maxlen=900)
        self.stream_id = uuid.uuid4().hex
        self.size = [0, 0]
        self.frames = self.bytes = self.empty = 0
        self.codec = self.profile_level = self.encoder = self.preset = self.target = None
        self.limit_bitrate = False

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
        }
        self.frames = self.bytes = self.empty = 0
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

    def __getattr__(self, name):
        return getattr(self.encoder, name)

    @property
    def target_bitrate(self):
        return self.encoder.target_bitrate

    @target_bitrate.setter
    def target_bitrate(self, value):
        self.encoder.target_bitrate = value

    def encode(self, frame, force_keyframe=False):
        start = time.perf_counter()
        answer = self.encoder.encode(frame, force_keyframe)
        self.metrics.record_encode(time.perf_counter() - start, frame.width, frame.height)
        context = getattr(self.encoder, 'codec', None)
        self.metrics.encoder = context.name if context else type(self.encoder).__name__
        self.metrics.target = getattr(self.encoder, 'target_bitrate', None)
        if self.metrics.encoder == 'libx264':
            self.metrics.preset = getattr(self.encoder, 'preset', 'medium')
        self.metrics.limit_bitrate = bool(self.metrics.encoder == 'libx264' and getattr(self.encoder, 'limit_bitrate', False))
        return answer

    def pack(self, packet):
        self.metrics.encoder = 'passthrough'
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

    async def next_frame(codec, track):
        if getattr(sender, slot) is None:
            metrics.codec = codec.mimeType
            metrics.profile_level = codec.parameters.get('profile-level-id')
            encoder = (encoder_factory or get_encoder)(codec)
            setattr(sender, slot, ObservedEncoder(encoder, metrics))
        result = await original(codec, track)
        metrics.record_output(result.payloads if result else ())
        return result

    sender._next_encoded_frame = next_frame
    return True


async def report_video(metrics, sender, link, family):
    start = time.monotonic()
    previous_receiver = getattr(link, 'receiver', None)
    previous_frames = getattr(previous_receiver, 'video_access_units', 0)
    while True:
        await asyncio.sleep(10)
        now = time.monotonic()
        elapsed, start = now - start, now
        receiver = getattr(link, 'receiver', None)
        frames = getattr(receiver, 'video_access_units', 0)
        decoder = getattr(receiver, 'video_decoder', None)
        row = metrics.snapshot(elapsed)
        row.update(
            aparelho=family,
            decoder=getattr(decoder, 'name', None),
            ctr_nativo=bool(getattr(receiver, 'native_ctr', False)),
            fps_recebido=round((frames - previous_frames) / elapsed, 2)
            if receiver is not None and receiver is previous_receiver else None,
            rota_ice=ice_route(sender.transport.transport),
        )
        previous_receiver, previous_frames = receiver, frames
        log.info('video_metrics %s', json.dumps(row, separators=(',', ':')))
