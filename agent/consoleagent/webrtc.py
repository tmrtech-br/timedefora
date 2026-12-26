"""Vídeo e áudio do console para o navegador do jogador (WebRTC, biblioteca aiortc).

- Vídeo: Remote Play direto até 60 quadros/s; captura do chiaki-ng até 30, largura máx. configurável.
  A janela precisa ficar visível (não minimizada nem coberta por outra janela).
- Áudio: somente a faixa fornecida pelo link do console. Sem faixa, segue só com vídeo e aviso.
- Uma conexão por console; uma nova oferta (reconexão) substitui a anterior. Revogar a sessão fecha a conexão.
As importações pesadas são feitas sob demanda: o agente funciona sem aiortc (responde "vídeo indisponível").
"""
from __future__ import annotations

import weakref
import asyncio
import contextlib
import fractions
import logging
import math
import queue
import threading
import time
from contextvars import ContextVar
from functools import wraps
from collections import deque
from collections.abc import Callable

from . import winutil
from .restart_guard import REFUSAL
from .media_telemetry import AudioTelemetry, VideoTelemetry, SourceTelemetry, trace_enabled, observe_sender, report_video, weak_callback, weak_owner

log = logging.getLogger('consoleagent.webrtc')
DEFAULT_ICE = [{'urls': 'stun:stun.l.google.com:19302'}]
_turn_logs = ContextVar('turn_logs', default=False)
_log_factory_installed = False


def _private_turn_transport(fn):
    @wraps(fn)
    async def wrapped(*args, **kwargs):
        global _log_factory_installed
        if not _log_factory_installed:
            previous = logging.getLogRecordFactory()
            def factory(*a, **kw):
                record = previous(*a, **kw)
                if _turn_logs.get() and record.name.startswith(('aiortc', 'aioice')):
                    record.msg, record.args = 'Diagnóstico de transporte TURN omitido.', ()
                    record.exc_info = record.exc_text = record.stack_info = None
                return record
            logging.setLogRecordFactory(factory)
            _log_factory_installed = True
        offer = kwargs.get('offer')
        if offer is None:
            offer = next((arg for arg in args[1:4] if isinstance(arg, dict) and ('ice_servers' in arg or 'sdp' in arg)), {})
        token = _turn_logs.set(bool(offer.get('ice_servers')))
        try:
            return await fn(*args, **kwargs)
        finally:
            _turn_logs.reset(token)
    return wrapped


def acknowledge_fallback_capacity(entry):
    if entry.get('capacity_notice_sent'):
        entry['capacity_ack'].set()


async def notify_fallback_capacity(entry, current, close, *, timeout=8, interval=0.25):
    """Repete o aviso até o ACK ou prazo, sem encerrar o peer."""
    import json
    deadline = asyncio.get_running_loop().time() + timeout
    ack = entry['capacity_ack']
    while current() and not ack.is_set():
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            break
        channel = entry.get('control_channel')
        if channel is not None and channel.readyState == 'open':
            try:
                channel.send(json.dumps({'reason': 'capacidade_esgotada'}))
                entry['capacity_notice_sent'] = True
            except Exception:
                log.info('Aviso de capacidade não enviado: canal indisponível.')
        try:
            await asyncio.wait_for(ack.wait(), min(interval, remaining))
        except asyncio.TimeoutError:
            pass
    # A disputa de capacidade não encerra o peer: o encoder tenta novamente.


class WebRtcUnavailable(Exception):
    pass


class N12CodecUnavailable(WebRtcUnavailable):
    code = 'n12_codec_incompativel'


class N12HostCapacity(WebRtcUnavailable):
    code = 'n12_capacidade_host'


def _require():
    try:
        import aiortc  # noqa: F401
        import av  # noqa: F401
        import numpy  # noqa: F401
        from .aioice_compat import ensure_bounded_close
        from .dtls_compat import ensure_dtls12
        ensure_dtls12()  # Antes de criar qualquer peer/certificado de mídia.
        ensure_bounded_close()
    except (ImportError, RuntimeError) as e:
        raise WebRtcUnavailable('Vídeo no navegador indisponível: instale aiortc e numpy no agente '
                                f'(pip install -r requirements.txt). Detalhe: {e}') from e


def guard_transport(transport, allowed):
    """Corta também pacotes já codificados e retransmissões pedidas por NACK."""
    if allowed is None:
        return
    send = getattr(transport, '_send_rtp', None)
    if send is None:
        raise WebRtcUnavailable('Transporte sem suporte ao corte protegido de mídia.')

    async def send_rtp(packet):
        if not allowed():
            raise ConnectionError('Geração de mídia revogada.')
        await send(packet)

    transport._send_rtp = send_rtp


def guard_track(track, allowed):
    """Revoga também recv em andamento; um track antigo nunca volta a transmitir."""
    if allowed is None:
        return track
    receive = track.recv
    revoked = False

    async def recv():
        nonlocal revoked
        from aiortc.mediastreams import MediaStreamError
        if revoked or not allowed():
            revoked = True
            track.stop()
            raise MediaStreamError
        value = await receive()
        if not allowed():
            revoked = True
            track.stop()
            raise MediaStreamError
        return value

    track.recv = recv
    return track


def make_video_track(get_frame: Callable[[], object], max_width: int = 1280, fps: int = 30, *, source_info=None, diagnostics=None,
                     wait_frame=None, release_frame=None):
    """get_frame(): quadro atual do link — av.VideoFrame (Remote Play direto, já decodificado) ou matriz RGB
    (captura da janela do chiaki-ng) — ou None enquanto não há imagem (envia tela preta)."""
    import av
    import numpy as np
    from aiortc import VideoStreamTrack

    source_rate = fps if fps in (30, 60) else 30
    from aiortc.mediastreams import MediaStreamError

    class ConsoleVideoTrack(VideoStreamTrack):
        def __init__(self):
            super().__init__()
            self.source_metrics = SourceTelemetry() if trace_enabled() else None
            self.video_diagnostics = diagnostics
            self._source = None
            self._black = None
            self.frame_rate = source_rate
            self.max_width = max_width
            self.sent = deque(maxlen=181)           # janela de 3 s também a 60 FPS

        async def arrival_timestamp(self):
            """MEL-0082: espera o próximo quadro do console; o PTS segue o relógio real."""
            if self.readyState != 'live':
                raise MediaStreamError
            # Prazo de dois intervalos: sem imagem nova, repete o último quadro e mantém o fluxo.
            await wait_frame(2 / self.frame_rate)
            if self.readyState != 'live':
                raise MediaStreamError
            now = time.monotonic()
            if not hasattr(self, '_timestamp'):
                self._timestamp, self._start = 0, now
            else:
                # Passos inteiros de quadro: o H.264 usa base 1/30 e não aceita PTS repetido.
                step = 90000 // self.frame_rate
                self._timestamp = max(self._timestamp + step, round((now - self._start) * self.frame_rate) * step)
            return self._timestamp, fractions.Fraction(1, 90000)

        async def next_timestamp(self):
            if self.readyState != 'live':
                raise MediaStreamError
            now = time.monotonic()
            if not hasattr(self, '_timestamp'):
                self._timestamp, self._start = 0, now
            else:
                step = 90000 // self.frame_rate
                # Depois de uma captura lenta, não produzir uma rajada para recuperar o atraso.
                self._timestamp = max(self._timestamp + step, int((now - self._start) * self.frame_rate) * step)
                await asyncio.sleep(max(0, self._start + self._timestamp / 90000 - now))
            return self._timestamp, fractions.Fraction(1, 90000)

        def _grab(self):
            src = get_frame()
            if diagnostics is not None:
                source = source_info(src) if source_info is not None else None
                diagnostics.consume(source)
            if self.source_metrics is not None:
                self._source = source_info(src) if source_info is not None else None
                # Only dimensions, before resizing; no frame copy or extra source read.
                self.source_metrics.resolution = (None if src is None else
                    [src.width, src.height] if isinstance(src, av.VideoFrame) else
                    [int(src.shape[1]), int(src.shape[0])])
            if src is None:
                if self._black is None:
                    self._black = av.VideoFrame.from_ndarray(np.zeros((720, 1280, 3), dtype=np.uint8), format='rgb24')
                return self._black, False
            if isinstance(src, av.VideoFrame):      # quadro decodificado do console: sem conversão extra
                if src.width > self.max_width:
                    started = time.perf_counter() if diagnostics is not None else None
                    src = src.reformat(width=self.max_width, height=round(src.height * self.max_width / src.width) // 2 * 2)
                    if diagnostics is not None:
                        diagnostics.timing('scale', time.perf_counter() - started)
                return src, True
            started = time.perf_counter() if diagnostics is not None else None
            arr = src
            arr = np.ascontiguousarray(arr[: arr.shape[0] // 2 * 2, : arr.shape[1] // 2 * 2])   # yuv420 exige dimensões pares
            result = av.VideoFrame.from_ndarray(arr, format='rgb24')
            if result.width > self.max_width:
                result = result.reformat(width=self.max_width,
                                         height=round(result.height * self.max_width / result.width) // 2 * 2,
                                         interpolation='AREA')
            if diagnostics is not None:
                diagnostics.timing('scale', time.perf_counter() - started)
            return result, True

        def _observed_grab(self):
            started = time.monotonic()
            result = self._grab()
            return result, started, time.monotonic(), self._source

        async def recv(self):
            # Taxa limitada pelo codec (menor que a da origem) volta ao relógio fixo.
            driven = wait_frame is not None and self.frame_rate == source_rate
            clock = self.arrival_timestamp if driven else self.next_timestamp
            pts, time_base = await clock()
            if self.source_metrics is None:
                frame, real = await asyncio.get_running_loop().run_in_executor(None, self._grab)
            else:
                submitted = time.monotonic()
                (frame, real), started, finished, source = await asyncio.get_running_loop().run_in_executor(None, self._observed_grab)
                self.source_metrics.record(source, submitted, started, finished, time.monotonic())
            if real:
                self.sent.append(time.monotonic())
            frame.pts, frame.time_base = pts, time_base
            return frame

        def stop(self):
            super().stop()
            if release_frame is not None:
                release_frame()

        def fps(self) -> float | None:
            now = time.monotonic()
            recent = [t for t in self.sent if now - t <= 3]
            if not recent:
                return 0.0 if self.sent else None
            # Inclui a espera sem quadros na janela: uma imagem congelada reduz a taxa.
            # O relógio do Windows pode repetir timestamps; sem intervalo não há medição.
            elapsed = now - recent[0]
            return round((len(recent) - 1) / elapsed, 1) if elapsed > 0 else None

    return ConsoleVideoTrack()


def make_link_video_track(link, max_width: int = 1280, *, diagnostics=None, frame_driven=False):
    """A trilha decodificada acompanha a troca de receiver na mesma conexão do navegador."""
    def source_info(frame):
        receiver = getattr(link, 'receiver', None)
        evidence = getattr(receiver, '_video_evidence', None)
        # Replacement during sampling is unknown, never a false attribution.
        if frame is not None and evidence is not None and evidence[0] is frame:
            return receiver, evidence[1], evidence[2]
        return None

    sent = [None]                                   # último quadro lido do link
    subscribed = [None, None]                       # receptor observado e seu aviso
    arrived = [None]

    def release_frame():
        receiver, listener = subscribed
        subscribed[0] = subscribed[1] = None
        if receiver is not None:
            receiver.remove_video_listener(listener)

    async def wait_frame(timeout):
        receiver = getattr(link, 'receiver', None) if link.running else None
        if not hasattr(receiver, 'add_video_listener'):   # sem receptor: ritmo fixo, sem laço ocupado
            release_frame()
            await asyncio.sleep(timeout / 2)
            return
        loop = asyncio.get_running_loop()
        if arrived[0] is None:
            arrived[0] = asyncio.Event()
        if receiver is not subscribed[0]:
            release_frame()
            event = arrived[0]
            listener = lambda: loop.call_soon_threadsafe(event.set)
            receiver.add_video_listener(listener)
            subscribed[0], subscribed[1] = receiver, listener
        deadline = loop.time() + timeout
        while True:
            arrived[0].clear()
            if receiver.latest_video is not sent[0]:     # já há quadro ainda não enviado
                return
            remaining = deadline - loop.time()
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(arrived[0].wait(), remaining)
            except asyncio.TimeoutError:
                return

    def get_frame():
        sent[0] = link.video_frame() if link.running else None
        return sent[0]

    max_width = max(max_width, getattr(link, 'video_max_width', 0))
    # Só links com receptor avisam a chegada; captura de janela continua no relógio fixo.
    driven = frame_driven and hasattr(link, 'receiver')
    return make_video_track(get_frame, max_width,
                            fps=getattr(link, 'video_fps', 30), source_info=source_info, diagnostics=diagnostics,
                            wait_frame=wait_frame if driven else None,
                            release_frame=release_frame if driven else None)


class _AudioClock:
    """Mantém a cadência de 20 ms e salta também o PTS quando perde prazos."""

    def __init__(self):
        self.deadline = None
        self.pts = 0

    def catch_up(self):
        skipped = max(0, int((time.monotonic() - self.deadline + 1e-9) / .020))
        self.deadline += skipped * .020
        self.pts += skipped * 960
        return skipped

    async def wait(self):
        if self.deadline is None:
            self.deadline = time.monotonic()
        self.deadline += .020
        delay = self.deadline - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        # O próprio sleep pode retornar tarde se o event loop ficar bloqueado.
        return self.catch_up()


def make_audio_track(*, allow_global_loopback=False):
    """Diagnóstico local isolado: captura global somente com opt-in explícito.

    Nunca usar nas sessões WebRTC de jogadores. Desligado antes mesmo de importar soundcard.
    """
    if allow_global_loopback is not True:
        return None
    try:
        import soundcard as sc
    except Exception:
        return None
    import av
    import numpy as np
    from aiortc import MediaStreamTrack

    RATE, BLOCK = 48000, 960                      # 20 ms por quadro de áudio

    class LoopbackAudioTrack(MediaStreamTrack):
        kind = 'audio'

        def __init__(self):
            super().__init__()
            self._q: queue.Queue = queue.Queue(maxsize=2)  # 40 ms de PCM pendente
            self._run = True
            self._clock = _AudioClock()
            self._audio_metrics = AudioTelemetry()
            self._thread = threading.Thread(target=self._reader, daemon=True, name='audio-loopback')
            self._thread.start()

        def _reader(self):
            com = None
            try:
                if winutil.IS_WIN:
                    import ctypes
                    ole32 = ctypes.windll.ole32
                    result = ole32.CoInitializeEx(None, 0)
                    # S_OK e S_FALSE exigem CoUninitialize na mesma thread.
                    if result not in (0, 1):
                        raise RuntimeError(f'CoInitializeEx falhou: {result}')
                    com = ole32
                spk = sc.default_speaker()
                mic = sc.get_microphone(id=str(spk.name), include_loopback=True)
                with mic.recorder(samplerate=RATE, channels=2, blocksize=BLOCK) as rec:
                    while self._run:
                        data = rec.record(numframes=BLOCK)
                        try:
                            self._q.put_nowait(data)
                        except queue.Full:
                            try:
                                self._q.get_nowait()      # consumidor pode ter retirado antes
                            except queue.Empty:
                                pass
                            else:
                                self._audio_metrics.record(discarded=BLOCK / RATE)
                            self._q.put_nowait(data)
                        self._audio_metrics.record(pending=self._q.qsize() * BLOCK / RATE)
            except Exception as e:
                log.warning('captura de áudio parou: %s', e)
            finally:
                if com is not None:
                    com.CoUninitialize()

        async def recv(self):
            skipped = await self._clock.wait()
            loop = asyncio.get_running_loop()
            try:
                data = await loop.run_in_executor(None, lambda: self._q.get(timeout=0.1))
            except queue.Empty:
                data = np.zeros((BLOCK, 2), dtype=np.float32)       # silêncio se a captura atrasar
            skipped += self._clock.catch_up()
            self._audio_metrics.record(skipped=skipped, pending=self._q.qsize() * BLOCK / RATE)
            pcm = (np.clip(data[:BLOCK], -1, 1) * 32767).astype(np.int16).reshape(1, -1)
            frame = av.AudioFrame.from_ndarray(pcm, format='s16', layout='stereo')
            frame.sample_rate, frame.pts, frame.time_base = RATE, self._clock.pts, fractions.Fraction(1, RATE)
            self._clock.pts += BLOCK
            return frame

        def stop(self):
            self._run = False
            try:
                if threading.current_thread() is not self._thread:
                    self._thread.join(timeout=1.0)
                    if self._thread.is_alive():
                        log.warning('event=audio.loopback_stop_timeout timeout=1.0')
            finally:
                super().stop()

    return LoopbackAudioTrack()


DIRECT_RELEASE_SECONDS = 1.0  # folga para uma codificação ainda em andamento terminar


def release_for_direct(entry, track, n12_context=None):
    """Card 449: "direto custa 0" também depois de uma recodificação."""
    if track is None or track.fallback:
        return
    for encoder in entry.get('n12_encoders', ()):
        release = getattr(encoder, 'release_direct', None)
        if callable(release):
            release()
    slot, entry['n12_slot'] = entry.get('n12_slot'), None
    if slot is not None:
        slot.release()
    if n12_context is not None:
        n12_context['slot'] = None
    if entry.get('capacity_blocked'):
        entry['video_restored']()  # há imagem de novo: o episódio de lotação acaba aqui


def set_output_fps(entry, track, fps):
    """Troca a saída entre 30 e 60; só sobe com o ponto extra reservado. Devolve False sem sobra."""
    if fps == track.frame_rate:
        return True
    slot = entry.get('n12_slot') if entry is not None else None
    if fps == 60 and slot is not None and not slot.resize(60):
        return False
    track.frame_rate = fps
    if fps == 30 and slot is not None:
        slot.shrink_pending = True
    return True


def attach_fps_adapter(sender, track, controller, *, entry=None, allowed=None):
    """MEL-0135: REMB e perda do navegador escolhem 30 ou 60 FPS; falha aqui nunca derruba o vídeo."""
    from aiortc import rtp

    original = weak_callback(sender._handle_rtcp_packet)
    ssrc = sender._ssrc
    track.frame_rate = controller.fps

    slot = entry.get('n12_slot') if entry is not None else None
    if slot is not None and controller.fps == 30:
        slot.resize(30)  # nenhum encoder aberto ainda: o ponto extra da admissão volta a ficar livre.

    def apply(new):
        if new is not None and new != track.frame_rate:
            # Reserva antes de subir: sem sobra continua em 30, sem cair para o processador.
            if (new == 60 and allowed is not None and not allowed()) or not set_output_fps(entry, track, new):
                controller.deny_up()
                log.info('event=fps.adapt fps=30 motivo=sem_vaga')
                return
            log.info('event=fps.adapt fps=%s motivo=%s trocas=%s', new, controller.reason, controller.switches)

    async def handle(packet):
        try:
            if isinstance(packet, rtp.RtcpPsfbPacket) and packet.fmt == rtp.RTCP_PSFB_APP:
                bitrate, ssrcs = rtp.unpack_remb_fci(packet.fci)
                if ssrc in ssrcs:
                    apply(controller.on_remb(bitrate))
            elif isinstance(packet, (rtp.RtcpRrPacket, rtp.RtcpSrPacket)):
                for report in packet.reports:
                    if report.ssrc == ssrc:
                        apply(controller.on_loss(report.fraction_lost))
        except Exception:  # noqa: BLE001 - adaptação não pode afetar o vídeo
            log.debug('Adaptação de FPS ignorou um relatório.', exc_info=True)
        await original(packet)

    sender._handle_rtcp_packet = handle


def connect_passthrough_feedback(sender, track, *, max_bitrate=None):
    from aiortc.rtp import (RTCP_PSFB_APP, RTCP_PSFB_PLI, RTCP_RTPFB_NACK,
                           RtcpPsfbPacket, RtcpRrPacket, RtcpSrPacket, RtcpRtpfbPacket,
                           unpack_remb_fci)
    from remoteplay.media.encoded_h264 import log_repasse

    handle_feedback = weak_callback(sender._handle_rtcp_packet)
    send_keyframe = weak_callback(sender._send_keyframe)
    track.on_fallback_frame = send_keyframe

    def keyframe():
        if not track.fallback:
            track.request_keyframe()
        send_keyframe()

    async def feedback(packet):
        if getattr(track, 'n12_policy_enabled', False) and isinstance(packet, (RtcpRrPacket, RtcpSrPacket)):
            for report in packet.reports:
                if report.ssrc == sender._ssrc:
                    track.n12_loss = (time.monotonic(), report.fraction_lost * 100 / 256)
        if getattr(track, 'tolerant_enabled', False) and not getattr(track, 'n12_policy_enabled', False):
            if isinstance(packet, (RtcpRrPacket, RtcpSrPacket)):
                if any(r.ssrc == sender._ssrc and r.fraction_lost > 0 for r in packet.reports):
                    track.report_damage('perda')
            elif (isinstance(packet, RtcpRtpfbPacket) and packet.fmt == RTCP_RTPFB_NACK
                  and packet.media_ssrc == sender._ssrc and packet.lost):
                track.report_damage('nack')
            elif (isinstance(packet, RtcpPsfbPacket) and packet.fmt == RTCP_PSFB_PLI
                  and packet.media_ssrc == sender._ssrc):
                track.report_damage('pli')
        if ((not track.fallback or getattr(track, 'tolerant_enabled', False)
             or getattr(track, 'n12_policy_enabled', False))
                and isinstance(packet, RtcpPsfbPacket) and packet.fmt == RTCP_PSFB_APP):
            try:
                bitrate, ssrcs = unpack_remb_fci(packet.fci)
            except ValueError:
                pass
            else:
                if sender._ssrc in ssrcs:
                    if getattr(track, 'n12_policy_enabled', False):
                        track.n12_remb = (time.monotonic(), bitrate)
                    track.apply_bandwidth(min(bitrate,max_bitrate) if max_bitrate is not None else bitrate)
        await handle_feedback(packet)

    sender._send_keyframe = keyframe
    sender._handle_rtcp_packet = feedback

    next_frame = getattr(sender, '_next_encoded_frame', None)
    if next_frame is not None:
        next_frame = weak_callback(next_frame)
        installed = False
        last_timestamp = -1
        previous_fallback = bool(track.fallback)

        async def observed_frame(codec, source_track):
            nonlocal installed, last_timestamp, previous_fallback
            result = await next_frame(codec, source_track)
            if (getattr(track, 'n12_policy_enabled', False) and previous_fallback
                    and not track.fallback and result and result.payloads):
                wrapper = getattr(sender, '_RTCRtpSender__encoder', None)
                encoder = getattr(wrapper, 'encoder', wrapper)
                reset = getattr(encoder, 'reset', None)
                if callable(reset):
                    reset()  # O encode anterior terminou antes da liberação do contexto.
            previous_fallback = bool(track.fallback)
            if getattr(track, 'tolerant_enabled', False) and result and result.payloads:
                # libx264 rounds input PTS to its frame clock; Packet uses 90 kHz.
                # Keep that rounding from moving RTP backwards at a mode change.
                result.timestamp = max(last_timestamp + 1, result.timestamp)
                last_timestamp = result.timestamp
            if not installed and not track.fallback and result and result.payloads:
                # BUNDLE pode trocar o transporte durante a negociação da oferta.
                transport = sender.transport
                send_rtp = weak_callback(transport._send_rtp)

                async def sent_rtp(data):
                    passthrough = not track.fallback
                    await send_rtp(data)
                    # O transporte pode ser compartilhado com áudio e também envia RTCP.
                    if (passthrough and len(data) >= 12 and data[0] >> 6 == 2
                            and not 192 <= data[1] <= 223
                            and int.from_bytes(data[8:12], 'big') == sender._ssrc):
                        track.first_packet_sent()

                transport._send_rtp = sent_rtp
                installed = True
            return result

        sender._next_encoded_frame = observed_frame
    sender = weak_owner(sender)


def connection_ice_servers(offer: dict, fallback: list) -> list:
    """Config efêmera só para este peer; origem autenticada pela API do agente."""
    servers = offer.get('ice_servers')
    if not isinstance(servers, list) or not 1 <= len(servers) <= 16:
        return fallback
    for server in servers:
        if not isinstance(server, dict):
            return fallback
        urls = server.get('urls')
        urls = [urls] if isinstance(urls, str) else urls
        if not isinstance(urls, list) or not 1 <= len(urls) <= 16:
            return fallback
        for url in urls:
            if not isinstance(url, str) or not url.startswith(('stun:', 'turn:', 'turns:')):
                return fallback
            if url.startswith(('turn:', 'turns:')) and any(
                not isinstance(server.get(k), str) or not server[k] for k in ('username', 'credential')
            ):
                return fallback
    return servers


_n12_cpu_lock = threading.Lock()
_n12_lifecycle_lock = threading.Lock()
_n12_cpu_worker = None
_n12_cpu_cache = (None, 0.0)
_n12_cpu_stop = threading.Event()


def _n12_cpu_monitor(stop_event, *, clock=time.monotonic):
    """Mantém a janela de três segundos na mesma thread que consulta o psutil."""
    global _n12_cpu_cache
    window = deque(maxlen=3)
    while not stop_event.is_set():
        try:
            import psutil
            started = clock()
            value = psutil.cpu_percent(interval=1.0)
            # Também limita o ritmo se um provedor retornar antes do intervalo solicitado.
            if stop_event.wait(max(0.0, 1.0 - (clock() - started))):
                break
            window.append(value)
            with _n12_cpu_lock:
                _n12_cpu_cache = (max(window), clock()) if len(window) == 3 else (None, 0.0)
        except Exception:
            window.clear()
            with _n12_cpu_lock:
                _n12_cpu_cache = (None, 0.0)
            if stop_event.wait(1):
                break


def start_n12_cpu_monitor():
    global _n12_cpu_worker, _n12_cpu_cache
    with _n12_lifecycle_lock:
        with _n12_cpu_lock:
            if _n12_cpu_worker is None or not _n12_cpu_worker.is_alive():
                _n12_cpu_cache = (None, 0.0)
                _n12_cpu_stop.clear()
                _n12_cpu_worker = threading.Thread(target=_n12_cpu_monitor, args=(_n12_cpu_stop,), name='n12-cpu', daemon=True)
                _n12_cpu_worker.start()


def stop_n12_cpu_monitor():
    global _n12_cpu_worker, _n12_cpu_cache
    with _n12_lifecycle_lock:
        with _n12_cpu_lock:
            worker = _n12_cpu_worker
            _n12_cpu_stop.set()
        if worker and worker is not threading.current_thread():
            worker.join()
        with _n12_cpu_lock:
            if _n12_cpu_worker is worker:
                _n12_cpu_worker = None
                _n12_cpu_cache = (None, 0.0)


def _n12_cpu_sample():
    start_n12_cpu_monitor()
    with _n12_cpu_lock:
        value, sampled_at = _n12_cpu_cache
    age = time.monotonic() - sampled_at
    return (value, sampled_at) if value is not None and 0 <= age <= 5 else (None, time.monotonic())


async def n12_host_sample():
    """Amostra o host fora da serialização por console."""
    from .video_quality import sample_gpu
    cpu, sampled_at = _n12_cpu_sample()
    gpu = await asyncio.to_thread(sample_gpu)
    return cpu, gpu, sampled_at


async def n12_admission(offer, link, config, *, host_sample=None, allow_60=True):
    """Reserva antes de trocar o peer, conservando-o em caso de recusa."""
    from .n12_policy import h264_decision_details, initial_admission, source_compatible, source_profile_name
    from .n12_slots import NVENC_SLOTS
    receiver = getattr(link, 'receiver', None)
    buffer = getattr(receiver, 'encoded', None)
    source_codec = getattr(getattr(receiver, '_session', None), 'codec', None)
    compatible = source_compatible(offer.get('sdp'), buffer) if source_codec == 'h264' else None
    if compatible is True and not callable(getattr(link, 'encoded_video_track', None)):
        compatible = False
    profile = source_profile_name(buffer) if compatible is True else None
    if compatible is True and profile is None:
        compatible = False
    fps = 60 if allow_60 and getattr(link, 'video_fps', 30) == 60 else 30
    cpu, gpu, sampled_at = host_sample if host_sample is not None else await n12_host_sample()
    age = time.monotonic() - sampled_at
    if age < 0 or age > 5:
        cpu, gpu = None, None  # Espera longa não transforma telemetria antiga em capacidade.
    gpu_pct = gpu.get('nvenc_pct') if isinstance(gpu, dict) else None
    state, reason, slot = initial_admission(compatible=compatible, fps=fps, cpu_percent=cpu,
        nvenc_percent=gpu_pct, slots=NVENC_SLOTS, config=config, now=time.monotonic())
    if fps == 60 and state.mode in ('software', 'reject'):
        base_state, base_reason, base_slot = initial_admission(compatible=compatible, fps=30, cpu_percent=cpu,
            nvenc_percent=gpu_pct, slots=NVENC_SLOTS, config=config, now=time.monotonic())
        if base_state.mode == 'nvenc':
            fps, state, reason, slot = 30, base_state, base_reason, base_slot
    source_id, source_level, offered = h264_decision_details(offer.get('sdp'), buffer)
    log.info('event=n12.decisao modo=%s motivo=%s perfil_fonte=%s nivel_fonte=%s perfis_oferta=%s',
             state.mode, reason, source_id, source_level, offered)
    if state.mode == 'reject':
        raise N12HostCapacity('Capacidade do host indisponível para iniciar vídeo.')
    from collections import Counter
    return {'mode': state.mode, 'reason': reason, 'slot': slot, 'config': config,
            'fps': fps, 'profile': profile or 'main', 'compatible': compatible,
            'metrics': Counter({reason: 1})}


def n12_relay_ceiling(encoder, cap_kbps):
    """Ajusta o teto de sessão existente; não recria nem abre encoder."""
    if cap_kbps is not None:
        if not hasattr(encoder, '_n12_relay_original_max'):
            encoder._n12_relay_original_max = encoder.max_bitrate
            encoder._n12_relay_original_session = getattr(encoder, 'session_ceiling', None)
        encoder.max_bitrate = min(encoder._n12_relay_original_max, cap_kbps * 1000)
        if encoder._n12_relay_original_session is not None:
            encoder.session_ceiling = min(encoder._n12_relay_original_session, cap_kbps * 1000)
        encoder.target_bitrate = min(encoder.target_bitrate, encoder.max_bitrate)
    elif hasattr(encoder, '_n12_relay_original_max'):
        encoder.max_bitrate = encoder._n12_relay_original_max
        if encoder._n12_relay_original_session is not None:
            encoder.session_ceiling = encoder._n12_relay_original_session
        del encoder._n12_relay_original_max
        del encoder._n12_relay_original_session


async def n12_control(track, sender, context):
    """Aplica a política somente com feedback e telemetria recentes."""
    from dataclasses import replace
    from .n12_policy import Limits, Sample, State, decide, relay_decision
    from .media_telemetry import ice_route
    from .n12_slots import NVENC_SLOTS
    from .video_quality import sample_gpu
    config = context['config']
    limits = Limits(cpu_percent=config.cpu_limit, nvenc_percent=config.nvenc_limit,
                    bad_seconds=config.bad_seconds, good_seconds=config.good_seconds,
                    cooldown_seconds=config.cooldown_seconds, max_sample_gap=config.max_sample_gap)
    session_started = time.monotonic()
    estimator_limits = replace(limits, bad_seconds=max(config.estimador_sustentado_seconds, limits.bad_seconds))
    state = State(mode='nvenc' if track.fallback else 'passthrough',
                  last_change=session_started if track.fallback else None)
    gpu, gpu_at = None, 0.0
    relay_since = None
    relay_last_sample = None
    estimator_state = state
    estimator_cap = False
    while track.readyState == 'live':
        now = time.monotonic()
        try:
            if now - gpu_at >= 5:
                gpu = await asyncio.to_thread(sample_gpu)
                gpu_at = time.monotonic()
                now = gpu_at
            with track._state_lock:
                feedback = track.bandwidth_samples[-1] if track.bandwidth_samples else None
                loss = getattr(track, 'n12_loss', None)
                rtt = getattr(sender, '_RTCRtpSender__rtt', None)
                fresh = (feedback is not None and now - feedback[0] <= config.max_sample_gap
                         and loss is not None and now - loss[0] <= config.max_sample_gap
                         and type(rtt) in (int, float) and math.isfinite(rtt) and rtt >= 0)
                remb = getattr(track, 'n12_remb', None)
                estimator_bad = None
                if (config.n12_estimador_teto and feedback is not None and remb is not None
                        and 0 <= now - feedback[0] <= limits.max_sample_gap
                        and 0 <= now - remb[0] <= limits.max_sample_gap
                        and feedback[1] > 0 and remb[1] > 0):
                    estimator_bad = remb[1] < feedback[1] * 0.5
                bad = None if not fresh else (((feedback[2] > 0 or not config.n12_estimador_teto)
                      and not (estimator_bad is True and not track.fallback)
                      and feedback[1] > feedback[2] * 1.15)
                      or loss[1] >= config.loss_percent or rtt * 1000 >= config.rtt_ms)
                if (bad and getattr(track, 'n8_remb_enabled', False)
                        and track.ramp_since is not None and track.remb_growth_at is not None
                        and now - track.ramp_since < track.ramp_grace_seconds
                        and now - track.remb_growth_at <= track.ramp_growth_seconds):
                    bad = None
                actual_mode = 'nvenc' if track.fallback else 'passthrough'
                if state.mode != actual_mode:
                    state = replace(state, mode=actual_mode, bad_since=None, good_since=None,
                                    last_change=track.last_change or now)
                    reason = 'rede_recuperada' if actual_mode == 'passthrough' else 'fallback_trilha'
                    context['metrics'][reason] += 1
                    log.info('event=n12.decisao modo=%s motivo=%s', actual_mode, reason)
                fps = context['fps']
                used = NVENC_SLOTS.used()
                sessions = used if fps == 30 else (used + 1) // 2
                sample = Sample(now, True, fps, sessions, None, bad,
                                gpu.get('nvenc_pct') if isinstance(gpu, dict) else None)
                proposed, reason = decide(state, sample, limits)
                if config.n12_estimador_teto:
                    if now - session_started < config.estimador_inicio_seconds:
                        estimator_bad = None
                    if estimator_state.mode != state.mode or estimator_state.last_change != state.last_change:
                        estimator_state = replace(estimator_state, mode=state.mode,
                                                  last_change=state.last_change, bad_since=None, good_since=None)
                    estimator_proposed, estimator_reason = decide(
                        estimator_state, replace(sample, network_bad=estimator_bad), estimator_limits)
                    if state.mode == 'passthrough' and estimator_proposed.mode == 'nvenc':
                        proposed, reason = estimator_proposed, 'estimador_baixo'
                        estimator_cap = True
                    elif estimator_cap and state.mode == 'nvenc':
                        proposed = replace(state, bad_since=None, good_since=None)
                        track.n12_recovery_ready = False
                    estimator_state = estimator_proposed
                cap = None
                if config.n12_relay_cap:
                    try:
                        route = ice_route(sender.transport.transport)
                    except (AttributeError, TypeError):
                        route = None
                    cap = relay_decision(route, config)
                    if cap is None or (relay_last_sample is not None and now - relay_last_sample > limits.max_sample_gap):
                        relay_since = None
                    if cap is not None and relay_since is None:
                        relay_since = now
                    relay_last_sample = now
                    if cap is not None:
                        track.n12_recovery_ready = False
                        available = (sessions < (limits.nvenc_30_sessions if fps == 30 else limits.nvenc_60_sessions) and isinstance(gpu, dict)
                                     and type(gpu.get('nvenc_pct')) in (int, float)
                                     and 0 <= gpu['nvenc_pct'] < limits.nvenc_percent)
                        sustained = relay_since is not None and now - relay_since >= limits.bad_seconds
                        cooled = state.last_change is None or now - state.last_change >= limits.cooldown_seconds
                        if state.mode == 'passthrough' and available and sustained and cooled:
                            proposed, reason = replace(state, mode='nvenc', last_change=now,
                                                       bad_since=None, good_since=None), 'relay_teto'
                        elif state.mode == 'nvenc':
                            proposed = replace(state, bad_since=None, good_since=None)
                if estimator_cap:
                    cap = min(cap, config.relay_cap_kbps) if cap is not None else config.relay_cap_kbps
                context['relay_cap_kbps'] = cap
                for encoder in context.get('encoders', ()):
                    n12_relay_ceiling(encoder, cap)
                if state.mode == 'passthrough' and proposed.mode == 'nvenc':
                    # A leitura da telemetria não reserva o recurso; outra
                    # sessão pode ter ocupado a última vaga desde a amostra.
                    slot = NVENC_SLOTS.try_acquire(fps)
                    if slot is None:
                        state = replace(state, bad_since=None, good_since=None)
                        context['metrics']['capacidade_aguardando'] += 1
                    else:
                        context['slot'] = slot
                        if context.get('entry') is not None:
                            context['entry']['n12_slot'] = slot
                        for encoder in context.get('encoders', ()):
                            encoder.n12_preallocated_slot = slot
                        try:
                            track.n12_recovery_ready = False
                            track.use_fallback('n12_rede')
                        except BaseException:
                            slot.release()
                            context['slot'] = None
                            if context.get('entry') is not None:
                                context['entry']['n12_slot'] = None
                            for encoder in context.get('encoders', ()):
                                if getattr(encoder, 'n12_preallocated_slot', None) is slot:
                                    encoder.n12_preallocated_slot = None
                            raise
                        state = proposed
                        context['metrics'][reason] += 1
                        log.info('event=n12.decisao modo=nvenc motivo=%s', reason)
                elif state.mode == 'nvenc' and proposed.mode == 'passthrough':
                    track.n12_recovery_ready = (context.get('compatible') is True and bool(track.recoverable))
                else:
                    state = proposed
                    if bad is not False:
                        track.n12_recovery_ready = False
        except Exception:
            log.warning('event=n12.decisao motivo=telemetria_indisponivel', exc_info=True)
            track.n12_recovery_ready = False
            relay_since = relay_last_sample = None
            estimator_state = replace(estimator_state, bad_since=None, good_since=None)
            state = replace(state, bad_since=None, good_since=None)
        await asyncio.sleep(1)


class WebRtcHub:
    """Conexões WebRTC ativas: console_id → (session_id, conexão, faixas)."""

    STUCK_SECONDS = 30            # card 468: acima disso o fechamento é considerado preso
    MAX_STUCK_CLOSES = 3          # card 470: fechamentos pendentes tolerados ao religar a sessão admitida

    def __init__(self, ice_servers: list | None = None, max_width: int = 1280, audio: bool = True,
                 max_kbps: int = 6000, *, experimental_h264_passthrough: bool = False,
                 android_disable_n12_auto_video: bool = True,
                 video_h264_passthrough_tolerant_enabled: bool = False,
                 video_h264_passthrough_low_seconds: float = 3.0,
                 n8_remb_ramp_enabled: bool = False, n8_remb_grace_seconds: float = 25.0,
                 n8_remb_growth_seconds: float = 2.0,
                 video_h264_preset: str | None = None, prefer_h264: bool = False,
                 video_h264_hardware: str | None = None, video_h264_limit_bitrate: bool = False,
                 video_diagnostics_enabled: bool = False, video_frame_driven_enabled: bool = False,
                 video_fps_adaptive_enabled: bool = False,
                 performance_diagnostics_enabled: bool = False, performance_diagnostics_dir=None,
                 perf_summary_enabled: bool = False, perf_summary_interval_s: float = 10.0,
                 resource_budget=None, resource_cleanup_timeout=30.0, video_h264_fallback_limit=2):
        if (type(resource_cleanup_timeout) not in (int, float)
                or not math.isfinite(resource_cleanup_timeout) or resource_cleanup_timeout <= 0):
            raise ValueError('Timeout de cleanup de orçamento inválido.')
        self.resource_cleanup_timeout = resource_cleanup_timeout
        self.resource_budget = resource_budget  # Opt-in; política calibrada/injetada pelo host.
        from .video_encoder import FallbackSlots
        self.fallback_slots = FallbackSlots(video_h264_fallback_limit)
        self.performance_diagnostics_enabled = performance_diagnostics_enabled
        self.performance_diagnostics_dir = performance_diagnostics_dir
        self.perf_summary_enabled = perf_summary_enabled
        self.perf_summary_interval_s = perf_summary_interval_s
        self.video_diagnostics_enabled = video_diagnostics_enabled
        self.video_frame_driven_enabled = video_frame_driven_enabled
        self.video_fps_adaptive_enabled = video_fps_adaptive_enabled
        from .capacity_outages import CapacityOutages
        self.capacity_outages = CapacityOutages()
        self.video_60fps_enabled = False  # parâmetro do painel (card 449): desligado = vídeo recodificado sai a 30
        self.ice = ice_servers or DEFAULT_ICE
        self.max_width, self.audio = max_width, audio
        self.android_disable_n12_auto_video = android_disable_n12_auto_video
        self.experimental_h264_passthrough = experimental_h264_passthrough
        self.video_h264_passthrough_tolerant_enabled = video_h264_passthrough_tolerant_enabled
        self.video_h264_passthrough_low_seconds = video_h264_passthrough_low_seconds
        self.n8_remb_ramp_enabled = n8_remb_ramp_enabled
        self.n8_remb_grace_seconds = n8_remb_grace_seconds
        self.n8_remb_growth_seconds = n8_remb_growth_seconds
        self.video_h264_preset = video_h264_preset
        self.video_h264_hardware = video_h264_hardware
        self.video_h264_limit_bitrate = video_h264_limit_bitrate
        self.prefer_h264 = prefer_h264
        self.peers: dict[str, dict] = {}
        self._closing: dict[str, list[dict]] = {}
        self._reserved_closes = 0
        # Locais de answer mantêm o lock vivo, inclusive enquanto aguardam a vez.
        self._negotiating = weakref.WeakValueDictionary()
        self.max_kbps = max_kbps
        self.on_stuck = None          # card 468: chamado quando um fechamento passa do limite

    def set_video_60fps(self, enabled):
        """Aplica o parâmetro do painel, inclusive em sessões ativas, sem reconectar ninguém.

        Chamado a cada consulta de status: quem ficou sem ponto extra tenta de novo quando sobrar.
        """
        self.video_60fps_enabled = enabled is True
        for entry in list(self.peers.values()):
            output = entry.get('fps_output')
            if output is None:
                continue
            controller = output['controller']
            up = (self.video_60fps_enabled and output['can60']
                  and (controller is None or controller.fps == 60))
            track = output['track']
            set_output_fps(entry, track, 60 if up else 30)
            context = output.get('n12')
            if context is not None:
                context['fps'] = track.frame_rate  # a próxima reserva N12 pede o que vai sair
            slot = entry.get('n12_slot')
            if track.frame_rate == 30 and slot is not None:
                slot.shrink_unclaimed()

    async def answer(self, console_id: str, session_id: str, offer: dict, link, on_input=None, media_allowed=None, console_name=None,
                     *, admitted=False) -> tuple[dict, str]:
        """Card 449: registra a falta de vídeo por lotação em volta da admissão."""
        try:
            result = await self._admit(console_id, session_id, offer, link, on_input, media_allowed, console_name, admitted=admitted)
        except N12HostCapacity:
            current = self.peers.get(console_id)
            if current is None or current.get('capacity_blocked'):
                self.capacity_outages.begin(session_id, free=self._capacity_free, attached=False)
            raise
        if not (self.peers.get(console_id) or {}).get('capacity_blocked'):
            self.capacity_outages.end(session_id)
        return result

    def _make_room(self):
        """Placa lotada: uma sessão a 60 passa a 30 antes de alguém ficar sem vídeo (60 é só sobra)."""
        from .n12_slots import NVENC_SLOTS
        if NVENC_SLOTS.has_free():
            return False
        for entry in list(self.peers.values()):
            slot, output = entry.get('n12_slot'), entry.get('fps_output')
            if slot is None or slot.released or slot.cost < 2:
                continue
            if output is not None:  # sem saída ainda: a negociação em curso confere o ponto no fim
                output['track'].frame_rate = 30
                if output.get('n12') is not None:
                    output['n12']['fps'] = 30
            slot.resize(30)
            log.info('event=fps.adapt fps=30 motivo=lotacao')
            return True
        return False

    def _capacity_free(self):
        from .n12_slots import NVENC_SLOTS
        return NVENC_SLOTS.has_free()

    def _video_blocked(self, entry, blocked):
        """A conexão viva passou a ficar (ou deixou de ficar) sem imagem por falta de vaga."""
        if not any(current is entry for current in self.peers.values()):
            return  # aviso atrasado de conexão já fechada: reabriria um episódio que ninguém fecha
        entry['capacity_blocked'] = blocked
        entry['video_restored'] = lambda: self._video_blocked(entry, False)
        if blocked:
            self.capacity_outages.begin(entry['session_id'], free=self._capacity_free, attached=True)
        else:
            self.capacity_outages.end(entry['session_id'])

    async def _admit(self, console_id: str, session_id: str, offer: dict, link, on_input=None, media_allowed=None, console_name=None,
                     *, admitted=False) -> tuple[dict, str]:
        """Uma negociação por console de cada vez.

        Antes, a oferta nova fechava a anterior no meio da negociação: a anterior morria com CancelledError (503 no
        navegador), o navegador reenviava, e se negociar levasse mais que o intervalo de reenvio nenhuma terminava.
        Agora a nova espera a anterior concluir (cada passo tem limite) e só então a substitui.
        """
        n12 = getattr(link, 'n12_auto_video', None)
        if (self.android_disable_n12_auto_video and offer.get('device_family') == 'android'
                and getattr(n12, 'enabled', False) is True):
            log.info('event=n12.decisao modo=legado motivo=cliente_android')
            n12 = None
        host_sample = None
        if getattr(n12, 'enabled', False) is True:
            from .n12_policy import offer_has_h264, offer_has_supported_h264
            if not offer_has_h264(offer.get('sdp')):
                if getattr(n12, 'enabled_explicit', False):
                    log.warning('event=n12.decisao modo=recusado motivo=codec_incompativel')
                    raise N12CodecUnavailable('A oferta não contém H.264 compatível com a conexão.')
                log.info('event=n12.decisao modo=legado motivo=codec_incompativel')
                n12 = None
            elif not offer_has_supported_h264(offer.get('sdp')):
                if getattr(n12, 'enabled_explicit', False):
                    log.warning('event=n12.decisao modo=recusado motivo=perfil_h264_nao_suportado')
                    raise N12CodecUnavailable('A oferta não contém perfil H.264 suportado.')
                log.info('event=n12.decisao modo=legado motivo=perfil_h264_nao_suportado')
                n12 = None
            else:
                host_sample = await n12_host_sample()
        lock = self._negotiating.setdefault(console_id, asyncio.Lock())
        async with lock, self._readmission(console_id, admitted) as stuck:
            n12_context = None
            n12_slot = None
            if getattr(n12, 'enabled', False) is True:
                async def admit_n12():
                    return await n12_admission(offer, link, n12, host_sample=host_sample,
                                               allow_60=self.video_60fps_enabled)
                try:
                    n12_context = await admit_n12()
                except N12HostCapacity:
                    if not self._make_room():
                        raise
                    n12_context = await admit_n12()
                else:
                    if n12_context.get('mode') == 'software' and self._make_room():
                        n12_context = await admit_n12()
                n12_slot = n12_context['slot']
            software_lease = None
            if n12_context is not None and n12_context.get('mode') == 'software':
                from .video_encoder import FallbackCapacityError
                try:
                    software_lease = self.fallback_slots.reserve()
                except FallbackCapacityError:
                    raise N12HostCapacity('Capacidade de vídeo indisponível; tente novamente.') from None
            legacy_slot = None
            reuse_own_slot = False
            from .n12_policy import offer_has_h264
            sdp = offer.get('sdp')
            h264_possible = not sdp or offer_has_h264(sdp)
            quality = getattr(link, 'video_quality_experiment', None)
            quality_nvenc = getattr(quality, 'enabled', False) is True and getattr(quality, 'mode', None) == 'encode'
            standard_nvenc = (self.prefer_h264 and self.video_h264_hardware == 'nvenc'
                              and not self.experimental_h264_passthrough
                              and getattr(link, 'video_max_width', 0) != 1920)
            if n12_context is None and h264_possible and (standard_nvenc or quality_nvenc):
                from .n12_slots import NVENC_SLOTS
                wanted_fps = 60 if self.video_60fps_enabled and getattr(link, 'video_fps', 30) == 60 else 30
                legacy_slot = NVENC_SLOTS.try_acquire(wanted_fps)
                if legacy_slot is None and wanted_fps == 60:
                    legacy_slot = NVENC_SLOTS.try_acquire(30)
                if legacy_slot is None:
                    # PC cheio: a reconexão do mesmo console aproveita o ponto da conexão anterior.
                    reuse_own_slot = console_id not in stuck and any(
                        e.get('n12_slot') is not None and not e['n12_slot']._released for e in
                        [self.peers.get(console_id) or {}, *self._closing.get(console_id, [])])
                    if not reuse_own_slot:
                        if self._make_room():
                            legacy_slot = NVENC_SLOTS.try_acquire(30)
                        if legacy_slot is None:
                            raise N12HostCapacity('Capacidade NVENC indisponível; tente novamente.')
                n12_slot = legacy_slot
            # AUD-021: quem já nasce codificando em software (PS5 1080p, VP8, H.264 sem placa) ocupa uma das
            # mesmas vagas do fallback libx264. Repasse direto não codifica: não reserva.
            born_software = reuse_software_slot = False
            quality_on = getattr(quality, 'enabled', False) is True
            passthrough = hasattr(link, 'encoded_video_track') and (
                quality.mode == 'passthrough' if quality_on else
                self.experimental_h264_passthrough
                and not (self.prefer_h264 and getattr(link, 'video_max_width', 0) == 1920))
            hardware_path = h264_possible and (quality_nvenc or (
                self.prefer_h264 and self.video_h264_hardware in ('nvenc', 'qsv')
                and getattr(link, 'video_max_width', 0) != 1920))
            if n12_context is None and not passthrough and not hardware_path:
                from .video_encoder import FallbackCapacityError
                born_software = True
                try:
                    software_lease = self.fallback_slots.reserve()
                except FallbackCapacityError:
                    # Reconexão do mesmo console aproveita a vaga da conexão que será substituída.
                    reuse_software_slot = console_id not in stuck and any(
                        e.get('fallback_lease') is not None and not e['fallback_lease'].released for e in
                        [self.peers.get(console_id) or {}, *self._closing.get(console_id, [])])
                    if not reuse_software_slot:
                        raise N12HostCapacity('Capacidade de vídeo indisponível; tente novamente.') from None
            try:
                lease = None
                if self.resource_budget is not None:
                    from .resource_budget import ResourceDenied
                    try:
                        # Só o caminho H.264 de hardware conhecido dispensa reserva
                        # software inicial; ofertas incertas usam custo conservador.
                        hardware_path = (self.prefer_h264 and self.video_h264_hardware in ('nvenc', 'qsv')
                                         and not self.experimental_h264_passthrough
                                         and getattr(link, 'video_max_width', 0) != 1920)
                        previous = self.peers.get(console_id)
                        old_lease = previous.get('resource_lease') if previous else None
                        # Com fechamento preso no console, a troca de reserva esperaria para sempre:
                        # o par preso conserva o custo dele e o novo precisa de reserva própria.
                        if old_lease is not None and console_id not in stuck:
                            old_lease.hold_replacement()
                            try:
                                await self.confirm_closed(console_id)
                                # Transportes fechados não bastam: aguardar encoder/peer.
                                await asyncio.wait_for(asyncio.shield(previous['peer_close_task']), 20)
                                old_lease.release()
                                async def idle():
                                    while not old_lease.replacement_ready():
                                        await asyncio.sleep(.01)
                                await asyncio.wait_for(idle(), 5)
                                lease = old_lease.replace()
                            finally:
                                old_lease.cancel_replacement()
                            if not hardware_path:
                                try:
                                    lease.software()
                                except BaseException:
                                    lease.release()
                                    raise
                        else:
                            lease = self.resource_budget.admit(software=not hardware_path)
                    except ResourceDenied as error:
                        # Fora do cleanup: recusa nunca fecha o peer anterior.
                        raise WebRtcUnavailable(f'Orçamento de vídeo indisponível: {error}.') from None
                answer_started = False
                try:
                    if reuse_own_slot:
                        # O ponto só volta depois do fechamento comprovado do encoder anterior.
                        await self.confirm_closed(console_id)
                        legacy_slot = NVENC_SLOTS.try_acquire(wanted_fps) or NVENC_SLOTS.try_acquire(30)
                        if legacy_slot is None:
                            raise N12HostCapacity('Capacidade NVENC indisponível; tente novamente.')
                        n12_slot = legacy_slot
                    if reuse_software_slot:
                        await self.confirm_closed(console_id)
                        try:
                            software_lease = self.fallback_slots.reserve()
                        except FallbackCapacityError:
                            raise N12HostCapacity('Capacidade de vídeo indisponível; tente novamente.') from None
                    extra = {'console_name': console_name} if console_name else {}
                    if n12_context is not None:
                        extra['n12_context'] = n12_context
                    if software_lease is not None:
                        extra['software_lease'] = software_lease
                        if born_software:
                            extra['born_software'] = True
                    if legacy_slot is not None:
                        extra['legacy_slot'] = legacy_slot
                    if lease is not None:
                        extra['resource_lease'] = lease
                    answer_started = True
                    if media_allowed is None:
                        return await self._answer(console_id, session_id, offer, link, on_input, **extra)
                    return await self._answer(console_id, session_id, offer, link, on_input, media_allowed, **extra)
                except (Exception, asyncio.CancelledError):
                    entry = self.peers.get(console_id)
                    if n12_slot is not None and (entry is None or entry.get('n12_slot') is not n12_slot):
                        n12_slot.release()
                    if answer_started and (lease is None or (entry and entry.get('resource_lease') is lease)):
                        await self.close(console_id, session_id)
                    if lease is not None and not any(
                            e.get('resource_lease') is lease for e in
                            [*self.peers.values(), *(e for rows in self._closing.values() for e in rows)]):
                        lease.release()  # Falha antes de criar/anexar o peer.
                    raise

            finally:
                if software_lease is not None and not any(
                        entry.get('fallback_lease') is software_lease for entry in
                        [*self.peers.values(), *(e for rows in self._closing.values() for e in rows)]):
                    software_lease.release()
                if n12_slot is not None and not any(
                        entry.get('n12_slot') is n12_slot for entry in
                        [*self.peers.values(), *(e for rows in self._closing.values() for e in rows)]):
                    n12_slot.release()

    @_private_turn_transport
    async def _answer(self, console_id: str, session_id: str, offer: dict, link, on_input=None, media_allowed=None, console_name=None,
                      resource_lease=None, n12_context=None, legacy_slot=None, software_lease=None,
                      born_software=False) -> tuple[dict, str]:
        """link: video_frame() para a imagem e audio_track() do próprio console ou None (sem áudio)."""
        _require()
        from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription

        await self.close(console_id)                            # não bloqueia: o fechamento da anterior roda em segundo plano
        servers = [RTCIceServer(urls=s.get('urls'), username=s.get('username'), credential=s.get('credential'))
                   for s in connection_ice_servers(offer, self.ice)]
        pc = RTCPeerConnection(RTCConfiguration(iceServers=servers))
        import uuid
        from .ice_diagnostics import IceDiagnostic
        ice_diag = IceDiagnostic(log, pc, offer, uuid.uuid4().hex[:12])

        @pc.on('icegatheringstatechange')
        def _ice_gathering_diagnostic():
            ice_diag.state(pc.iceGatheringState)

        @pc.on('iceconnectionstatechange')
        def _ice_connection_diagnostic():
            ice_diag.state(pc.iceConnectionState)
        entry = {'session_id': session_id, 'pc': pc, 'video': None, 'audio': None, 'control': None,
                 'capacity_ack': asyncio.Event()}
        loop = asyncio.get_running_loop()

        def capacity_from_encoder():
            self._video_blocked(entry, True)
            def schedule():
                if self.peers.get(console_id) is not entry:
                    return
                self._make_room()  # o encoder tenta de novo sozinho e acha o ponto devolvido
                if entry.get('capacity_task') is not None:
                    return
                entry['capacity_ack'].clear()
                entry['capacity_notice_sent'] = False
                task = asyncio.create_task(notify_fallback_capacity(
                    entry, lambda: self.peers.get(console_id) is entry,
                    lambda: self.close(console_id, session_id)))
                entry['capacity_task'] = task
                def finished(done):
                    if entry.get('capacity_task') is done:
                        entry['capacity_task'] = None
                    if not done.cancelled() and done.exception() is not None:
                        log.error('Falha no aviso de capacidade.', exc_info=done.exception())
                task.add_done_callback(finished)
            try:
                loop.call_soon_threadsafe(schedule)
            except RuntimeError:
                log.info('Aviso de capacidade descartado: loop encerrado.')

        if resource_lease is not None:
            entry['resource_lease'] = resource_lease
        if n12_context is not None:
            entry['n12_slot'] = n12_context['slot']
            entry['n12_metrics'] = n12_context['metrics']
            entry['n12_encoders'] = []
            n12_context['encoders'] = entry['n12_encoders']
            n12_context['entry'] = entry
        if software_lease is not None:
            entry['fallback_lease'] = software_lease
        if legacy_slot is not None:
            entry['n12_slot'] = legacy_slot
            entry['n12_encoders'] = []
        self.peers[console_id] = entry
        from .video_quality import QualityExperiment
        quality = getattr(link, 'video_quality_experiment', None)
        if not isinstance(quality, QualityExperiment):
            quality = QualityExperiment()
        if n12_context is not None:
            from dataclasses import replace
            quality = replace(quality, enabled=True, profile=n12_context['profile'], source_resolution='inherit',
                              mode='passthrough' if n12_context['mode'] == 'passthrough' else 'encode',
                              mobile_capacity_fallback=True, max_kbps=max(10000, quality.max_kbps))
        quality_on = quality.enabled
        n8_lab = (n12_context is not None or (quality_on and quality.profile == 'main'
                  and getattr(link, 'n8_passthrough_lab_enabled', False) is True))
        quality_fallback = False
        mobile_capacity = None
        mobile_negotiation = None
        generic_quality_fallback = False
        def restore_mobile_negotiation():
            if mobile_negotiation is not None:
                method, transceiver, preferences = mobile_negotiation
                pc.setRemoteDescription = method
                transceiver._preferred_codecs = preferences
        if quality_on:
            from .h264_negotiation import enable_quality_for_connection
            # Peer novo e negociação serializada: addTrack reutiliza este sender
            # sem track; não cria outra m-line. Necessário para decidir telemetria
            # antes da criação do track. Coberto por asserções de SDP/sender.
            pc.addTransceiver('video', direction='sendonly')
            width = 1920 if getattr(link, 'video_max_width', 0) == 1920 else 1280
            fps = n12_context['fps'] if n12_context is not None and n12_context['mode'] != 'passthrough' else getattr(link, 'video_fps', 30)
            fps = fps if fps in (30, 60) else 30
            cause = enable_quality_for_connection(pc, offer['sdp'], profile=quality.profile,
                                                  width=width, fps=fps)
            fallback_causes = {'oferta_qualidade_incompativel', 'oferta_packetization_incompativel'}
            if quality.mobile_capacity_fallback:
                fallback_causes.update(('oferta_codec_incompativel', 'oferta_video_invalida'))
            if cause and cause not in fallback_causes:
                log.warning('quality_experiment_rejected motivo=%s largura=%s fps=%s', cause, width, fps)
                raise WebRtcUnavailable(f'Experimento de video indisponivel: {cause}.')
            if cause:
                # Decisão por conexão, antes de capturar opções no encoder/piso.
                # Não alterar configuração do link nem a sessão Remote Play.
                if quality.mobile_capacity_fallback:
                    from .h264_negotiation import enable_mobile_for_connection
                    transceiver = next(t for t in pc.getTransceivers() if t.kind == 'video')
                    mobile_negotiation = (pc.setRemoteDescription, transceiver, list(transceiver._preferred_codecs))
                    try:
                        mobile_capacity = enable_mobile_for_connection(pc, offer['sdp'], width=width, fps=fps)
                    except Exception as error:
                        mobile_capacity = None
                        restore_mobile_negotiation()
                        log.warning('event=h264.mobile_capacity motivo=erro_negociacao tipo=%s acao=padrao_720p30',
                                    type(error).__name__)
                    generic_quality_fallback = cause == 'oferta_codec_incompativel'
                    if mobile_capacity is not None:
                        log.info('event=h264.mobile_capacity perfil=%s nivel=%s largura=%s fps=%s teto_kbps=%s',
                                 mobile_capacity.profile, mobile_capacity.level, mobile_capacity.width,
                                 mobile_capacity.fps, mobile_capacity.max_kbps)
                from aiortc.sdp import SessionDescription
                import re
                profiles = sorted({str(c.parameters.get('profile-level-id', '')).lower()
                    for m in SessionDescription.parse(offer['sdp']).media if m.kind == 'video'
                    for c in m.rtp.codecs if c.mimeType.lower() == 'video/h264'
                    and re.fullmatch(r'[0-9a-fA-F]{6}', str(c.parameters.get('profile-level-id', '')))})
                family = offer.get('device_family')
                family = family if family in ('ios', 'android', 'desktop') else 'unknown'
                log.warning('quality_experiment_fallback motivo=%s device_family=%s perfis=%s acao=%s',
                            cause, family, ','.join(profiles[:16]) or 'nenhum',
                            'capacidade_ofertada' if mobile_capacity is not None else 'padrao_720p30')
                quality, quality_on, quality_fallback = QualityExperiment(), False, True
        if quality_on and quality.host_sampling is False:
            log.info('quality_host_sampling aplicado=false')
        performance = None
        if self.performance_diagnostics_enabled or quality_on:
            from .perf_diagnostics import start_performance
            from .config import DEFAULT_PATH
            receiver = getattr(link, 'receiver', None)
            platform = str(getattr(link, '_video_platform', None) or
                           getattr(getattr(receiver, '_session', None), 'type', '')).lower()
            performance = start_performance(True, self.performance_diagnostics_dir or DEFAULT_PATH.parent / 'diagnostics',
                platform, asyncio.get_running_loop(), receiver,
                summary_enabled=self.perf_summary_enabled, summary_interval_s=self.perf_summary_interval_s, flags={
                    'native_ctr': bool(getattr(link, '_native_ctr', False)),
                    'fec': bool(getattr(link, '_fec_enabled', True)),
                    'ps5_congestion_feedback': platform == 'ps5' and getattr(link, 'ps5_congestion_feedback', False) is True,
                    'passthrough': False if quality_fallback else (quality.mode == 'passthrough' if quality_on else self.experimental_h264_passthrough),
                    'frame_driven': self.video_frame_driven_enabled,
                    'video_diagnostics': self.video_diagnostics_enabled,
                    'prefer_h264': self.prefer_h264 or quality_on, 'limit_bitrate': self.video_h264_limit_bitrate or quality_on,
                    'audio': self.audio, 'hardware_nvenc': not quality_fallback and (quality_on or self.video_h264_hardware == 'nvenc'),
                    'hardware_qsv': not quality_fallback and not quality_on and self.video_h264_hardware == 'qsv'})
            entry['performance'] = performance
            if quality_on and performance is None:
                log.warning('quality_experiment_diagnostics indisponivel=true acao=conferir_permissoes_diretorio')
            if performance is not None:
                if quality_on and quality.host_sampling is not False:
                    from .video_quality import report_quality_host
                    entry['quality_host_task'] = asyncio.create_task(report_quality_host(performance))
                controller = getattr(link, '_controller', None) or getattr(getattr(link, 'device', None), 'controller', None)
                if controller is not None:
                    performance.attach_controller(controller)
        if on_input is not None:
            import json
            from remoteplay.media.webrtc_control import ControlChannel
            trace = _control_trace_for_link(link)
            control_options = {'performance': performance} if performance is not None else {}
            if getattr(link, 'controls_robust_enabled', False) is True:
                control_options['robust_controls'] = True
            if getattr(link, '_controls_robust_logged_session', None) != session_id:
                log.info('controls_robust aplicado=%s', 'true' if control_options.get('robust_controls') else 'false')
                link._controls_robust_logged_session = session_id
            entry['control'] = ControlChannel(on_input, control_trace=trace, **control_options).start()
            @pc.on('datachannel')
            def _datachannel(channel):
                if channel.label != 'locaplay-controls':
                    channel.close()
                    return
                if (self.peers.get(console_id) is not entry
                        or entry.get('control_channel') is not None
                        or entry.get('control_channel_closed')):
                    log.warning('WebRTC console %s: canal de controle duplicado ignorado', console_id[:8])
                    channel.close()
                    return
                entry['control_channel'] = channel
                last_probe = 0.0
                if control_options.get('robust_controls') is True:
                    close_channel = getattr(channel, 'close', None)
                    if callable(close_channel):
                        entry['control'].on_failure = close_channel

                @channel.on('close')
                def _control_closed():
                    if entry.get('control_channel') is not channel:
                        return
                    # Libera a referência do canal fechado e impede reabertura no mesmo peer (controlador já em parada).
                    entry['control_channel'] = None
                    entry['control_channel_closed'] = True
                    if entry.get('control_stop_task') is None:
                        entry['control_stop_attempts'] = entry.get('control_stop_attempts', 0) + 1
                        task = entry['control_stop_task'] = asyncio.create_task(entry['control'].stop())
                        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())

                @channel.on('message')
                def _message(payload):
                    nonlocal last_probe
                    if self.peers.get(console_id) is not entry or entry.get('control_channel') is not channel:
                        return
                    if payload == 'capacity-ack':
                        acknowledge_fallback_capacity(entry)
                        return
                    if isinstance(payload, str) and payload.startswith('ice-diag:'):
                        ice_diag.browser(payload)
                        return
                    if isinstance(payload, str) and payload.startswith('ping:'):
                        stamp = payload[5:]
                        now = time.monotonic()
                        if len(stamp) <= 15 and stamp.isascii() and stamp.isdecimal() and now - last_probe >= 0.5:
                            last_probe = now
                            channel.send(json.dumps({'pong': int(stamp)}))
                        return
                    entry['control'].submit(payload)
                    if performance is not None:
                        performance.safe('maximum', 'control_buffered_max_bytes', getattr(channel, 'bufferedAmount', None))
                    if entry['control'].closed:
                        channel.close()

        @pc.on('connectionstatechange')
        async def _state():
            log.info('WebRTC console %s: %s', console_id[:8], pc.connectionState)
            if pc.connectionState in ('failed', 'closed') and self.peers.get(console_id) is entry:
                await self.close(console_id)

        async def step(name: str, coro, limit: float):
            """Cada passo com limite: um passo travado vira erro com nome, nunca um agente mudo."""
            started = time.monotonic()
            outcome = 'erro'
            try:
                result = await asyncio.wait_for(coro, limit)
                outcome = 'ok'
                return result
            except asyncio.CancelledError:
                outcome = 'cancelado'
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    raise                                    # o navegador desistiu da requisição: repassa o cancelamento
                # A conexão foi fechada por fora (fim da sessão, falha) no meio da negociação: erro tratado, não 503.
                raise RuntimeError(f'a conexão de vídeo foi encerrada durante "{name}"; tente de novo') from None
            except asyncio.TimeoutError:
                outcome = 'timeout'
                log.error('WebRTC console %s: tempo esgotado em "%s"', console_id[:8], name)
                if self.peers.get(console_id) is entry:
                    await self.close(console_id)
                raise RuntimeError(f'tempo esgotado em "{name}" ({limit:.0f}s)') from None
            finally:
                stage = {'ler a oferta do navegador': 'oferta', 'preparar a resposta': 'resposta',
                         'coletar rotas de rede (STUN)': 'coleta_ice'}.get(name, 'outro')
                log.info('event=webrtc.etapa etapa=%s resultado=%s tempo_ms=%s',
                         stage, outcome, max(0, round((time.monotonic() - started) * 1000)))

        # Por padrão, codifique os quadros decodificados com o codec negociado
        # pelo navegador e deixe o encoder gerar os quadros-chave da sessão.
        # O método consulta o receiver atual; nunca retransmitir o último quadro de um link morto.
        # Repasse H.264 prende o receiver: o cliente refaz a oferta ao mudar video_generation.
        diagnostics = None
        if performance is not None:
            diagnostics = performance
            attach = getattr(getattr(link, 'receiver', None), 'attach_performance', None)
            if attach is not None:
                attach(performance)
        elif self.video_diagnostics_enabled:
            from .media_telemetry import VideoDiagnostics, report_video_diagnostics
            diagnostics = getattr(link, 'video_diagnostics', None)
            if diagnostics is None:
                diagnostics = VideoDiagnostics(udp_host=True)
            diagnostics.snapshot()  # Start one common window at attachment, before fallback decisions.
            entry['video_diagnostics_task'] = asyncio.create_task(report_video_diagnostics(diagnostics))
        if performance is not None and self.video_diagnostics_enabled and not self.perf_summary_enabled:
            from .media_telemetry import report_video_diagnostics
            diagnostics.snapshot()
            entry['video_diagnostics_task'] = asyncio.create_task(report_video_diagnostics(diagnostics))
        if performance is None and diagnostics is not None and getattr(diagnostics, '_measure_collection', False):
            from .media_telemetry import LoopLagProbe
            loop = asyncio.get_running_loop()
            def record_loop_delay(expected):
                now = loop.time()
                diagnostics.loop_delay(now, max(0, now - expected))
            entry['loop_delay_probe'] = LoopLagProbe(loop, record_loop_delay).start()
        decoded = make_link_video_track(link, self.max_width, diagnostics=diagnostics,
                                        frame_driven=self.video_frame_driven_enabled)
        source_fps = decoded.frame_rate
        if legacy_slot is not None:
            decoded.frame_rate = 60 if legacy_slot._cost == 2 else 30
        elif n12_context is not None and n12_context['mode'] == 'nvenc':
            decoded.frame_rate = min(decoded.frame_rate, n12_context['fps'])
        ps5_1080p = getattr(link, 'video_max_width', 0) == 1920
        ps5_h264 = not generic_quality_fallback and (quality_fallback or (ps5_1080p and (self.prefer_h264 or quality_on)))
        if quality_fallback:
            decoded.max_width = min(decoded.max_width, 1280)
            decoded.frame_rate = 30
        if ps5_h264:
            decoded.frame_rate = 30
        if mobile_capacity is not None:
            decoded.max_width = mobile_capacity.width
            decoded.frame_rate = min(getattr(link, 'video_fps', 30), mobile_capacity.fps)
        # Card 449: "possível a 60" (origem e limites fixos) é separado de "sair a 60 agora"
        # (parâmetro do painel e ponto disponível), que pode mudar durante a sessão.
        eligible_60 = source_fps == 60 and (mobile_capacity.fps >= 60 if mobile_capacity is not None
                                            else not quality_fallback and not ps5_h264)
        if (not self.video_60fps_enabled or (legacy_slot is not None and legacy_slot._cost < 2)
                or (n12_context is not None and n12_context['mode'] == 'nvenc' and n12_context['fps'] < 60)):
            decoded.frame_rate = min(decoded.frame_rate, 30)
        encoded = None
        passthrough = (n12_context is not None or (not quality_fallback and ((quality.mode == 'passthrough') if quality_on else (self.experimental_h264_passthrough and not ps5_h264))))
        if passthrough and hasattr(link, 'encoded_video_track'):
            encoded = link.encoded_video_track(decoded)
        elif passthrough:
            from remoteplay.media.encoded_h264 import log_repasse
            log_repasse(decoded, 'sem_buffer', 'acao=trilha_nao_criada')
        guard_track(decoded, media_allowed)
        if encoded is not None:
            encoded.n8_lab_logging = n8_lab
            if n12_context is not None:
                encoded.configure_tolerance(True, n12_context['config'].bad_seconds)
                encoded.n12_policy_enabled = True
                encoded.n12_recovery_ready = False
                def reserve_direct_fallback():
                    from .n12_slots import NVENC_SLOTS
                    if n12_context['mode'] == 'software':
                        return True
                    slot = n12_context.get('slot')
                    if slot is not None and not slot._released:
                        return True
                    fps = n12_context['fps']
                    slot = NVENC_SLOTS.try_acquire(fps)
                    if slot is None and fps == 60:
                        slot = NVENC_SLOTS.try_acquire(30)
                        if slot is not None:
                            n12_context['fps'] = 30
                            decoded.frame_rate = min(decoded.frame_rate, 30)
                    if slot is None and self._make_room():
                        slot = NVENC_SLOTS.try_acquire(30)
                        if slot is not None:
                            n12_context['fps'] = 30
                            decoded.frame_rate = min(decoded.frame_rate, 30)
                    if slot is None:
                        n12_context['metrics']['capacidade_aguardando'] += 1
                        if encoded._fallback_block_direct:
                            capacity_from_encoder()
                        return False
                    n12_context['slot'] = slot
                    entry['n12_slot'] = slot
                    for encoder in n12_context.get('encoders', ()):
                        encoder.n12_preallocated_slot = slot
                    return True
                encoded.on_fallback_request = reserve_direct_fallback
                encoded.on_video_blocked = lambda blocked: self._video_blocked(entry, blocked)
                if n12_context['mode'] != 'passthrough':
                    encoded.use_fallback('n12_inicial')
            elif self.video_h264_passthrough_tolerant_enabled:
                encoded.configure_tolerance(True, self.video_h264_passthrough_low_seconds)
            loop, track_ref = asyncio.get_running_loop(), weakref.ref(encoded)
            encoded.on_direct_resumed = lambda: loop.call_soon_threadsafe(
                loop.call_later, DIRECT_RELEASE_SECONDS,
                lambda: release_for_direct(entry, track_ref(), n12_context))
            encoded.video_diagnostics = diagnostics
            guard_track(encoded, media_allowed)
        entry['video'] = encoded or decoded
        video_sender = pc.addTrack(entry['video'])
        from .sender_clock import attach_sender_clock
        attach_sender_clock(video_sender, getattr(link, 'sender_perf_counter_enabled', False))
        guard_transport(video_sender.transport, media_allowed)
        metrics = VideoTelemetry()
        metrics.source = decoded.source_metrics
        metrics.diagnostics = diagnostics
        if diagnostics is not None and hasattr(diagnostics, 'series_tick'):
            from .media_telemetry import report_video_series
            entry['video_series_task'] = asyncio.create_task(report_video_series(metrics))  # F0.1, só leitura
        if performance is not None:
            metrics.performance = performance
            performance._sender = video_sender
        from .video_encoder import encoder_for
        floor_source = congestion_source = None
        if quality_on:
            from .video_quality import DirectFloor, attach_direct_floor
            from .media_telemetry import ice_route
            floor = DirectFloor(quality.direct_floor_kbps * 1000, fast=quality.fast_start)
            if diagnostics is not None and hasattr(diagnostics, 'floor_zero'):
                floor.on_zero = diagnostics.floor_zero   # F0.1: motivo do piso zerado
            sender_ref = weakref.ref(video_sender)
            def floor_source():
                sender = sender_ref()
                if sender is None:
                    return 0
                return floor.value(ice_route(sender.transport.transport),
                                   getattr(sender, '_RTCRtpSender__rtt', None))
            congestion_source = floor.congested
            attach_direct_floor(video_sender, floor)
        def make_encoder(codec):
            nonlocal mobile_capacity
            options = dict(preset=self.video_h264_preset,
                                  hardware=self.video_h264_hardware, limit_bitrate=self.video_h264_limit_bitrate,
                                  experimental_main=self.experimental_h264_passthrough, ps5_h264=ps5_h264,
                                  frame_rate_source=(lambda: decoded.frame_rate) if source_60 else None,
                                  quality_experiment=quality, floor_source=floor_source, congestion_source=congestion_source)
            try:
                encoder = encoder_for(codec, max_kbps, **options, mobile_capacity=mobile_capacity,
                    mobile_nvenc=n12_context is not None and n12_context['mode'] == 'nvenc')
            except ValueError as error:
                if mobile_capacity is None:
                    raise
                mobile_capacity = None
                decoded.max_width = min(decoded.max_width, 1280)
                decoded.frame_rate = 30
                log.warning('event=h264.mobile_capacity motivo=encoder_incompativel tipo=%s acao=padrao_720p30',
                            type(error).__name__)
                encoder = encoder_for(codec, max_kbps, **options)
            from .video_encoder import HardwareH264
            if isinstance(encoder, HardwareH264):
                encoder.fallback_slots = self.fallback_slots
                encoder.on_fallback_capacity = capacity_from_encoder
                encoder.on_capacity_recovered = lambda: self._video_blocked(entry, False)
            if legacy_slot is not None and isinstance(encoder, HardwareH264):
                encoder.n12_preallocated_slot = legacy_slot
            if n12_context is not None or isinstance(encoder, HardwareH264):
                entry.setdefault('n12_encoders', []).append(encoder)
            if n12_context is not None:
                if n12_context.get('relay_cap_kbps') is not None:
                    n12_relay_ceiling(encoder, n12_context['relay_cap_kbps'])
                encoder.n12_enabled = True
                encoder.n12_cpu_limit = n12_context['config'].cpu_limit
                encoder.n12_fallback_metric = lambda reason: n12_context['metrics'].update([reason])
                encoder.n12_preallocated_slot = n12_context['slot']
                if n12_context['mode'] == 'software' and getattr(encoder, 'hardware', None):
                    encoder.hardware = None
                    encoder._software_fallback = True
                    if software_lease is not None and software_lease.claim(encoder):
                        encoder._fallback_slot = True
                        encoder._fallback_lease = software_lease
                    encoder.profile = {'main': 'Main', 'high': 'High', 'baseline': 'Baseline'}[quality.profile]
                    encoder.level, encoder.preset, encoder.limit_bitrate = '40', 'medium', True
            if quality_on:
                encoder.rate_session = getattr(performance, 'session', None)
                encoder.ceiling_origin = ceiling_origin
                encoder.n8_passthrough_lab_enabled = n8_lab
            if resource_lease is not None:
                from .resource_budget import BudgetedEncoder
                encoder = BudgetedEncoder(encoder, resource_lease)
            return encoder
        h264_60 = mobile_capacity is not None or quality_on or (self.prefer_h264 and (self.video_h264_hardware in ('nvenc', 'qsv') or bool(self.video_h264_preset)))
        source_60 = eligible_60     # MEL-0135: origem a 60 FPS → encoder acompanha a taxa real
        max_kbps = offer.get('max_kbps', self.max_kbps)
        if quality_on:
            cap = quality.ceiling(decoded.frame_rate, 1920 if ps5_1080p else 1280)
            if n8_lab and mobile_capacity is None:
                cap = min(10000, quality.max_kbps)
            try:
                # Um limite explícito do painel continua soberano. Nunca eleva
                # bitrate só porque o operador ligou perfil/preset/AQ.
                max_kbps = min(cap, int(offer['max_kbps'])) if 'max_kbps' in offer else cap
            except (ValueError,TypeError,OverflowError):
                raise WebRtcUnavailable('Teto de bitrate experimental invalido.') from None
            if not 500 <= max_kbps <= 20000:
                raise WebRtcUnavailable('Teto de bitrate experimental fora do intervalo.')
            ceiling_fps = decoded.frame_rate
            ceiling_width = 1920 if ps5_1080p else 1280
            wide = ceiling_fps > 30 or ceiling_width >= 1920
            ceiling_origin = 'ceiling()' if (not wide and cap < quality.max_kbps) else 'experimento'
            if 'max_kbps' in offer and int(offer['max_kbps']) < cap:
                ceiling_origin = 'painel'
            log.info('quality_experiment_teto_sessao teto_kbps=%s origem=%s painel_kbps=%s experimento_kbps=%s '
                     'ceiling_kbps=%s agente_video_max_kbps=%s largura=%s fps=%s',
                     max_kbps, ceiling_origin, offer.get('max_kbps', 'ausente'), quality.max_kbps, cap,
                     self.max_kbps, ceiling_width, ceiling_fps)
            if quality.fast_start:
                floor.bitrate = max_kbps * 1000   # #363: rota direta saudavel parte do teto efetivo (painel x experimento)
        if (ps5_h264 or n12_context is not None) and not quality_on:
            try:
                max_kbps = min(int(max_kbps), self.max_kbps)
            except (ValueError, TypeError, OverflowError):
                max_kbps = self.max_kbps
            max_kbps = max(1, max_kbps)
        observed = observe_sender(video_sender, metrics, make_encoder)
        if mobile_capacity is not None and not observed:
            restore_mobile_negotiation()
            mobile_capacity = None
            decoded.max_width = min(decoded.max_width, 1280)
            decoded.frame_rate = 30
            ps5_h264, h264_60, source_60, eligible_60 = False, False, False, False
            log.warning('event=h264.mobile_capacity motivo=observador_indisponivel acao=padrao_720p30')
        if (resource_lease is not None or quality_on) and not observed:
            raise WebRtcUnavailable('Observador necessário para aplicar orçamento de vídeo.')
        if encoded is not None:
            if observed:
                if quality_on or n12_context is not None:
                    # Repasse não consegue reduzir a taxa da origem. Não começar
                    # enviando 10/15 Mbps por cima de um teto explícito de 6/8.
                    # Conservador até haver amostra real; REMB depois também é
                    # limitado pelo teto da sessão. Não altera o repasse legado.
                    requested_source_kbps = 10000 if n8_lab else (15000 if ps5_1080p else 10000)
                    if max_kbps < requested_source_kbps:
                        if n8_lab:
                            from remoteplay.media.encoded_h264 import log_repasse
                            log_repasse(encoded, 'teto_inferior_fonte', 'pedido_kbps=%s teto_kbps=%s acao=recodificar',
                                        requested_source_kbps, max_kbps)
                        encoded.use_fallback('teto')
                if n8_lab and self.n8_remb_ramp_enabled and (self.video_h264_passthrough_tolerant_enabled or n12_context is not None):
                    encoded.configure_n8_remb(True,
                        grace_seconds=self.n8_remb_grace_seconds,
                        growth_seconds=self.n8_remb_growth_seconds, ceiling_bps=max_kbps * 1000)
                connect_passthrough_feedback(video_sender, encoded,
                    max_bitrate=max_kbps * 1000 if (quality_on or n12_context is not None) else None)
                if n12_context is not None:
                    entry['n12_task'] = asyncio.create_task(n12_control(encoded, video_sender, n12_context))
            else:
                from remoteplay.media.encoded_h264 import log_repasse
                log_repasse(encoded, 'observador_indisponivel', 'acao=recodificar')
                encoded.use_fallback()
        if encoded is not None or self.prefer_h264 or quality_on or decoded.frame_rate == 60 or ps5_1080p:
            from aiortc import RTCRtpSender
            transceiver = next(t for t in pc.getTransceivers() if t.sender is video_sender)
            capabilities = RTCRtpSender.getCapabilities('video').codecs
            h264 = [c for c in capabilities if c.mimeType.lower() == 'video/h264']
            if not h264 and encoded is not None:
                raise WebRtcUnavailable('O navegador/agente não suporta o codec H.264 para repasse direto.')
            # O aiortc anuncia H.264 nível 3.1 (720p30). VP8 permite 1080p30/720p60 sem
            # prometer um nível H.264 que o navegador não negociou.
            if not quality_on and not ps5_h264 and (ps5_1080p or (decoded.frame_rate == 60 and encoded is None and not h264_60)):
                vp8 = [c for c in capabilities if c.mimeType.lower() == 'video/vp8']
                transceiver.setCodecPreferences(vp8 + [c for c in capabilities if c not in vp8])
            elif not quality_on and mobile_capacity is None:  # negociação já fixou o perfil desta conexão
                transceiver.setCodecPreferences(h264 if ps5_h264 or quality_on else h264 + [c for c in capabilities if c not in h264])
        if ps5_h264 and not quality_on and mobile_capacity is None:
            if not observed:
                raise WebRtcUnavailable('Observador necessario para H.264 PS5 seguro.')
            from .h264_negotiation import enable_main_for_connection
            cause = enable_main_for_connection(pc, offer['sdp'], allow_baseline=True,
                                               max_level=31 if quality_fallback else 40,
                                               allow_packetization0=quality_fallback)
            if cause == 'negociacao_indisponivel':
                raise WebRtcUnavailable('Negociacao H.264 PS5 indisponivel nesta versao.')
            if cause:
                decoded.max_width = min(decoded.max_width, 1280)
                if encoded is not None:
                    encoded.use_fallback()
        elif encoded is not None and observed and not quality_on:
            from .h264_negotiation import enable_main_for_connection
            from remoteplay.media.encoded_h264 import log_repasse
            cause = enable_main_for_connection(pc, offer['sdp'])
            if cause:
                log_repasse(encoded, cause, 'acao=recodificar')
                encoded.use_fallback()
        await step('ler a oferta do navegador', pc.setRemoteDescription(RTCSessionDescription(sdp=offer['sdp'], type=offer['type'])), 10)
        if self.video_diagnostics_enabled:
            from .media_telemetry import log_offer_codecs   # F0.4: só leitura
            log_offer_codecs('oferta', offer['sdp'], offer.get('device_family'))
        note = 'vídeo'
        if self.audio:
            a = link.audio_track()
            if a is not None:
                guard_track(a, media_allowed)
                entry['audio'] = a
                audio_sender = pc.addTrack(a)
                if performance is not None:
                    performance.audio_sender = audio_sender
                guard_transport(audio_sender.transport, media_allowed)
                note += ' e áudio'
            else:
                log.warning('event=audio.unavailable motivo=link_sem_audio acao=sessao_sem_audio')
                note += ' (audio indisponivel no link; sessao sem audio)'
        answer = await step('preparar a resposta', pc.createAnswer(), 10)
        from aiortc.sdp import SessionDescription
        video = next(m for m in SessionDescription.parse(answer.sdp).media if m.kind == 'video')
        if (legacy_slot is not None and (not video.rtp.codecs or
                video.rtp.codecs[0].mimeType.lower() != 'video/h264' or (ps5_h264 and not quality_on))):
            legacy_slot.release()
            entry['n12_slot'] = None
            legacy_slot = None
        if (born_software and not ps5_h264 and mobile_capacity is None and self.video_h264_hardware in ('nvenc', 'qsv')
                and video.rtp.codecs and video.rtp.codecs[0].mimeType.lower() == 'video/h264'):
            software_lease.release()  # negociou H.264 com a placa: a vaga de software fica livre
            entry.pop('fallback_lease', None)
        if self.video_diagnostics_enabled:
            from .media_telemetry import log_offer_codecs
            log_offer_codecs('resposta', answer.sdp, offer.get('device_family'))
        if ps5_h264 and (video.port == 0 or not video.rtp.codecs
                         or video.rtp.codecs[0].mimeType.lower() != 'video/h264'):
            raise WebRtcUnavailable('A oferta nao permite H.264 720p30 ou 1080p30 seguro.')
        if ps5_1080p:
            codec = video.rtp.codecs[0]
            log.info('ps5_psn_video navegador_codec=%s profile_level_id=%s largura_max=%s',
                     codec.mimeType, codec.parameters.get('profile-level-id', 'na'), decoded.max_width)
            if codec.mimeType.lower() == 'video/h264' and not ps5_h264:
                log.warning('ps5_psn_video limite_h264=720p30 acao=1080p_sem_garantia_no_navegador')
        warning = ''
        if (decoded.frame_rate == 60 and video.rtp.codecs[0].mimeType.lower() == 'video/h264' and encoded is None
                and not h264_60):
            decoded.frame_rate = 30
            warning = 'Limitado a 30 FPS: o codec H.264 negociado suporta até 720p30 neste agente.'
        elif getattr(link, 'requested_fps', 30) == 60 and getattr(link, 'kind', '') == 'chiaki':
            warning = 'Limitado a 30 FPS: a captura do chiaki-ng não aplica a configuração de 60 FPS.'
        if n12_context is not None:  # N12: a saída recodificada segue o mesmo painel (o software fica em 30)
            can60 = eligible_60 and n12_context['mode'] != 'software'
        else:
            can60 = (eligible_60 and encoded is None and entry['video'] is decoded
                     and (h264_60 or video.rtp.codecs[0].mimeType.lower() == 'video/vp8'))
        slot = entry.get('n12_slot')
        if slot is not None and slot.cost < 2:  # rebaixada durante a negociação (placa lotada)
            decoded.frame_rate = min(decoded.frame_rate, 30)
            if n12_context is not None:
                n12_context['fps'] = 30
        controller = None
        if self.video_fps_adaptive_enabled and can60 and n12_context is None:  # N12 tem política própria
            from .fps_adapter import FpsController
            if quality_on and quality.stable_fps and floor_source is not None:
                # Limiares relaxados (3,5 Mbps/8 s) somente com evidencia de rota saudavel.
                controller = FpsController(healthy=lambda: floor_source() > 0)
            else:
                controller = FpsController()
            attach_fps_adapter(video_sender, decoded, controller, entry=entry,
                               allowed=lambda: self.video_60fps_enabled)
            log.info('event=fps.adapt fps=30 motivo=inicio')
        entry['fps_output'] = {'track': decoded, 'can60': can60, 'controller': controller, 'n12': n12_context}
        await step('coletar rotas de rede (STUN)', pc.setLocalDescription(answer), 15)
        if performance is not None:
            await performance.network_sample()
        if observed:
            family = offer.get('device_family')
            if family not in ('ios', 'android', 'desktop'):
                family = None
            entry['metrics'] = metrics
            entry['device_family'] = family
            sender_ref = weakref.ref(video_sender)
            def current_route():
                sender_obj = sender_ref()
                transport = getattr(sender_obj, 'transport', None) if sender_obj is not None else None
                return ice_route(getattr(transport, 'transport', None)) if transport is not None else None
            entry['ice_route'] = current_route
            entry['telemetry'] = asyncio.create_task(report_video(metrics, video_sender, link, family, console_id, console_name))
        message = f'Transmissão de {note} iniciada.'
        if warning:
            message = f'{warning} {message}'
        answer = {'type': pc.localDescription.type, 'sdp': pc.localDescription.sdp}
        if getattr(link, 'controls_robust_enabled', False) is True:
            answer['controls_robust_enabled'] = True
        return answer, message

    async def close(self, console_id: str, session_id: str | None = None) -> None:
        """Retira a conexão e a fecha em SEGUNDO PLANO (com limite): fechar uma conexão presa não pode travar o agente."""
        e = self.peers.get(console_id)
        if not e or (session_id and e['session_id'] != session_id):
            return
        lease = e.get('resource_lease')
        if lease is not None and 'resource_watchdog' not in e:
            def expire():
                if lease.mark_cleanup_pending():
                    log.error('event=resource_budget.cleanup_pending action=quarantine '
                              'resources_retained=true recovery=confirm_closed_after_peer_cleanup')
            e['resource_watchdog'] = asyncio.get_running_loop().call_later(self.resource_cleanup_timeout, expire)
        if e.get('performance') is not None:
            e['performance'].close()
        if e.get('loop_delay_probe') is not None:
            e['loop_delay_probe'].cancel()
        if e.get('video_diagnostics_task') is not None:
            e['video_diagnostics_task'].cancel()
        if e.get('video_series_task') is not None:
            e['video_series_task'].cancel()
        if e.get('quality_host_task') is not None:
            e['quality_host_task'].cancel()
        if e.get('telemetry') is not None:
            e['telemetry'].cancel()
        if e.get('n12_task') is not None:
            e['n12_task'].cancel()
        if e.get('control') is not None:
            if e.get('control_stop_terminal'):
                raise RuntimeError('Fechamento do controle em estado terminal; recursos preservados.')
            control_task = e.get('control_stop_task')
            if control_task is None or (control_task.done() and (
                    control_task.cancelled() or control_task.exception() is not None)):
                e['control_stop_attempts'] = e.get('control_stop_attempts', 0) + 1
                control_task = e['control_stop_task'] = asyncio.create_task(e['control'].stop())
                control_task.add_done_callback(lambda task: None if task.cancelled() else task.exception())
            # A próxima conexão só pode instalar controles após neutralizar os
            # anteriores. Timeout conserva o peer e a mesma task para repetir.
            try:
                await asyncio.wait_for(asyncio.shield(control_task), 5)
            except (Exception, asyncio.CancelledError):
                if control_task.done() and (control_task.cancelled() or control_task.exception() is not None):
                    if e['control_stop_attempts'] >= 3:
                        e['control_stop_terminal'] = True
                        log.error('WebRTC: controle em estado terminal apos 3 tentativas; recursos preservados.')
                raise
        if self.peers.get(console_id) is not e:
            return  # Outra confirmação já encaminhou este peer para fechamento.
        self.peers.pop(console_id, None)
        self.capacity_outages.detach(e['session_id'])
        for t in (e['video'], e['audio']):
            if t is not None:
                try:
                    t.stop()
                except Exception:
                    pass

        self._closing.setdefault(console_id, []).append(e)
        if len(self._closing[console_id]) > 1:
            log.warning('WebRTC: fechamentos pendentes acumulados quantidade=%s', len(self._closing[console_id]))
        e['closing_task'] = self._close_peer(console_id, e)
        e['stuck_timer'] = asyncio.get_running_loop().call_later(self.STUCK_SECONDS, self._check_stuck, console_id, e)

    def _check_stuck(self, console_id, entry):
        """Card 468: limite do fechamento. Só marca e avisa: nada é cancelado nem liberado."""
        if entry not in self._closing.get(console_id, []) or self._close_finished(entry):
            return
        entry['close_stuck'] = True
        pc_task = entry.get('peer_close_task')
        # aiortc fecha sozinho quando o DTLS encerra; o segundo close() só espera o primeiro.
        internal = getattr(entry.get('pc'), '_RTCPeerConnection__closeTask', None)
        log.error('event=webrtc.fechamento_preso console=%s limite_s=%s espera=%s espera_interna=%s '
                  'resources_retained=true', console_id[:8], self.STUCK_SECONDS,
                  _await_chain(pc_task), _await_chain(internal))
        if self.on_stuck is not None:
            self.on_stuck()

    @staticmethod
    def _close_finished(entry):
        task = entry.get('peer_close_task')
        return (not entry.get('peer_close_terminal') and not entry.get('transport_disposal_terminal')
                and task is not None and task.done() and not task.cancelled() and task.exception() is None)

    @contextlib.asynccontextmanager
    async def _readmission(self, console_id, admitted):
        """Com fechamento preso, religar não pode acumular pares presos (encoder/NVENC) sem limite.

        O teto é do processo: cada negociação reserva o que ainda pode vir a ficar preso (o par
        atual e o novo, se ela falhar). Conferência e reserva não têm await entre si.
        """
        stuck = self.stuck()
        cost = 0
        if stuck:
            pending = sum(1 for rows in self._closing.values() for e in rows if not self._close_finished(e))
            cost = 1 + (console_id in self.peers)
            if not admitted or pending + self._reserved_closes + cost > self.MAX_STUCK_CLOSES:
                error = WebRtcUnavailable(REFUSAL)
                error.code = 'agent_restart_pending'
                raise error
        self._reserved_closes += cost
        try:
            yield stuck
        finally:
            self._reserved_closes -= cost

    def stuck(self) -> list:
        """Consoles com fechamento além do limite e ainda não concluído."""
        return [console_id for console_id, rows in self._closing.items()
                if any(e.get('close_stuck') and not self._close_finished(e) for e in rows)]

    def _close_peer(self, console_id, entry):
        async def close():
            if entry.get('peer_close_terminal'):
                raise RuntimeError('Fechamento WebRTC: peer em estado terminal; recursos preservados.')
            if entry.get('transport_disposal_terminal'):
                raise RuntimeError('Fechamento WebRTC: descarte em estado terminal; recursos preservados.')
            peer_task = entry.get('peer_close_task')
            disposal = entry.get('transport_disposal')
            if disposal is None:
                if peer_task is None or (peer_task.done() and
                                         (peer_task.cancelled() or peer_task.exception() is not None)):
                    peer_task = entry['peer_close_task'] = asyncio.create_task(entry['pc'].close())
                    peer_task.add_done_callback(consume)
                try:
                    # Nunca interromper close no meio: aiortc mantém um Future
                    # compartilhado que uma repetição cancelada pode envenenar.
                    await asyncio.wait_for(asyncio.shield(peer_task), 5)
                    return
                except asyncio.TimeoutError:
                    if peer_failed(terminal=False):
                        raise
                    disposal = entry['transport_disposal'] = asyncio.create_task(dispose())
                    disposal.add_done_callback(consume)
                except (Exception, asyncio.CancelledError):
                    peer_failed(terminal=False)
                    if peer_task.cancelled() and not asyncio.current_task().cancelling():
                        raise RuntimeError('Fechamento WebRTC cancelado internamente.') from None
                    raise
            # Repetições aguardam a MESMA limpeza, sem cancelar ICE.stop quando
            # ele já marcou state=closed mas ainda está fechando os sockets.
            try:
                await asyncio.wait_for(asyncio.shield(disposal), 5)
            except (Exception, asyncio.CancelledError):
                if disposal.done() and (disposal.cancelled() or disposal.exception() is not None):
                    # ICE pode ter marcado closed antes da falha: repetir stop
                    # nao comprova o descarte dos sockets parcialmente fechados.
                    entry['transport_disposal_terminal'] = True
                    log.error('WebRTC: descarte em estado terminal; recursos preservados.')
                raise
            # Descartar transportes nao conclui o close do peer nem o encoder.
            # Conserva _closing e o Future original ate a conclusao real.
            try:
                await asyncio.shield(peer_task)
            except (Exception, asyncio.CancelledError):
                # Cancelamento do chamador nao e falha do peer protegido.
                # Nao repetir close apos descarte: preserve recursos e exponha
                # a falha final sem recriar tasks a cada confirmacao.
                peer_failed()
                if peer_task.cancelled() and not asyncio.current_task().cancelling():
                    raise RuntimeError('Fechamento WebRTC cancelado internamente.') from None
                raise

        def peer_failed(*, terminal=True):
            peer_task = entry.get('peer_close_task')
            if peer_task is None or not peer_task.done():
                return False
            if not peer_task.cancelled() and peer_task.exception() is None:
                return False
            if terminal:
                entry['peer_close_terminal'] = True
            if not entry.get('peer_close_failure_logged'):
                entry['peer_close_failure_logged'] = True
                reason = 'CancelledError' if peer_task.cancelled() else type(peer_task.exception()).__name__
                state = 'peer_close_terminal' if terminal else 'peer_close_retry_pending'
                log.error('WebRTC card=291 peer=%s motivo=%s estado=%s '
                          'resources_retained=true', console_id[:8], reason, state)
            return True

        async def dispose():
            pc = entry['pc']
            transports = set()
            senders = {}
            for transceiver in pc.getTransceivers():
                transports.update((transceiver.sender.transport, transceiver.receiver.transport))
                senders[id(transceiver.sender)] = transceiver.sender
            if pc.sctp is not None:
                transports.add(pc.sctp.transport)
            if not transports:
                raise RuntimeError('Sem transportes WebRTC para comprovar descarte.')
            # ICE deve fechar mesmo se o shutdown DTLS ficar preso no envio.
            results = await asyncio.gather(
                *(sender.stop() for sender in senders.values() if callable(getattr(sender, 'stop', None))),
                *(transport.stop() for transport in transports),
                *(ice.stop() for ice in {transport.transport for transport in transports}),
                return_exceptions=True)
            if any(isinstance(result, BaseException) for result in results):
                raise RuntimeError('Falha ao descartar transportes WebRTC.')
            # Remover somente as referências extras após sender.stop(); uma
            # codificação ainda em thread conserva o encoder até terminar.
            entry.get('n12_encoders', []).clear()
            pc.remove_all_listeners()

        def consume(task):
            if not task.cancelled():
                task.exception()

        task = asyncio.create_task(close())
        def finished(task):
            # Preserva falhas para repetição e consome a exceção do fechamento em segundo plano.
            if task.cancelled() or task.exception() is not None:
                if not entry.get('peer_close_failure_logged'):
                    log.warning('WebRTC console %s: fechamento pendente.', console_id[:8])
            else:
                try:
                    for encoder in entry.get('n12_encoders', ()):
                        reset = getattr(encoder, 'reset', None)
                        if callable(reset):
                            reset()  # Peer e tarefas de encode já foram encerrados.
                except Exception:
                    log.exception('event=n12.cleanup motivo=encoder_nao_encerrado recursos_preservados=true')
                    return
                entry.get('n12_encoders', []).clear()
                stuck_timer = entry.get('stuck_timer')
                if stuck_timer is not None:
                    stuck_timer.cancel()
                fallback_lease = entry.get('fallback_lease')
                if fallback_lease is not None:
                    fallback_lease.release()
                n12_slot = entry.get('n12_slot')
                if n12_slot is not None:
                    n12_slot.release()
                lease = entry.get('resource_lease')
                if lease is not None:
                    def release_budget(peer_task):
                        if not peer_task.cancelled() and peer_task.exception() is None:
                            if lease.release() or lease.replacement_ready():
                                watchdog = entry.get('resource_watchdog')
                                if watchdog is not None:
                                    watchdog.cancel()
                    peer_task = entry.get('peer_close_task')
                    if peer_task is not None:
                        # Descarte de transportes sozinho não prova fim do encoder.
                        peer_task.add_done_callback(release_budget)
                pending = self._closing.get(console_id, [])
                if entry in pending:
                    pending.remove(entry)
                if not pending:
                    self._closing.pop(console_id, None)
        task.add_done_callback(finished)
        return task

    async def confirm_closed(self, console_id: str, session_id: str | None = None):
        """Só confirma limpeza após fechar o transporte; falha conserva referência para repetir."""
        await self.close(console_id, session_id)
        for entry in list(self._closing.get(console_id, [])):
            if session_id and entry['session_id'] != session_id:
                continue
            if entry.get('peer_close_terminal'):
                raise RuntimeError('Fechamento WebRTC: peer em estado terminal; recursos preservados.')
            if entry.get('transport_disposal_terminal'):
                raise RuntimeError('Fechamento WebRTC: descarte em estado terminal; recursos preservados.')
            if entry.get('close_stuck') and not self._close_finished(entry):
                raise RuntimeError('Fechamento WebRTC preso; recursos preservados até o reinício.')
            task = entry['closing_task']
            if task.done() and (task.cancelled() or task.exception() is not None):
                # Retry explicito: conserva peer e lease, sem iniciar outra
                # tentativa em segundo plano ao devolver a falha anterior.
                task = entry['closing_task'] = self._close_peer(console_id, entry)
            await asyncio.wait_for(asyncio.shield(task), 20)

    def cleanup_state(self, console_ids) -> dict:
        """Card 420: etapa do fechamento, somente leitura (não fecha nem repete nada)."""
        entries = [e for c in console_ids for e in
                   ([self.peers[c]] if c in self.peers else []) + self._closing.get(c, [])]

        def step(task_key, terminal_key):
            found = set()
            for e in entries:
                task = e.get(task_key)
                if e.get(terminal_key):
                    found.add('terminal')
                elif task is None:
                    found.add('nao_iniciado')
                elif not task.done():
                    found.add('pendente')
                elif task.cancelled() or task.exception() is not None:
                    found.add('falhou')
                else:
                    found.add('concluido')
            # Com mais de uma conexão, informa a que está mais longe de fechar.
            return next((s for s in ('terminal', 'pendente', 'falhou', 'nao_iniciado', 'concluido')
                         if s in found), 'sem_conexao')

        return dict(controle=step('control_stop_task', 'control_stop_terminal'),
                    pc_close=step('peer_close_task', 'peer_close_terminal'),
                    descarte=step('transport_disposal', 'transport_disposal_terminal'))

    def fps(self, console_id: str) -> float | None:
        e = self.peers.get(console_id)
        return e['video'].fps() if e and e['video'] is not None else None

    def video_quality(self, console_id: str) -> dict | None:
        """Retorna retrato somente-leitura da qualidade efetiva de vídeo da sessão ativa."""
        entry = self.peers.get(console_id)
        if not entry:
            return None
        metrics = entry.get('metrics')
        if metrics is None:
            return None
        last = metrics.last_report if isinstance(metrics.last_report, dict) else {}
        codec = last.get('codec') or metrics.codec
        profile_level = last.get('perfil_nivel') or metrics.profile_level
        encoder = last.get('encoder') or metrics.encoder
        resolution = last.get('resolucao') or list(metrics.size)
        if resolution == [0, 0]:
            resolution = None
        target_bps = last.get('bitrate_alvo_bps') if last.get('bitrate_alvo_bps') is not None else metrics.target
        eff_bps = last.get('bitrate_efetivo_bps')
        route = last.get('rota_ice')
        if route is None and callable(entry.get('ice_route')):
            try:
                route = entry['ice_route']()
            except Exception:
                route = None
        fps_sent = last.get('fps_enviado')
        if fps_sent is None:
            fps_sent = self.fps(console_id)
        return {
            'codec': codec,
            'profile_level': profile_level,
            'encoder': encoder,
            'preset': last.get('preset') or metrics.preset,
            'resolution': resolution,
            'fps_received': last.get('fps_recebido'),
            'fps_sent': round(fps_sent, 2) if isinstance(fps_sent, (int, float)) else None,
            'bitrate_target_kbps': round(target_bps / 1000) if isinstance(target_bps, (int, float)) else None,
            'bitrate_effective_kbps': round(eff_bps / 1000) if isinstance(eff_bps, (int, float)) else None,
            'route_ice': route,
            'encoder_recreations_per_min': last.get('encoder_recriacoes_por_min'),
            'encoder_recreations_total': metrics.encoder_recreations_total,
            'forced_idrs': last.get('idrs_forcados'),
            'forced_idrs_total': metrics.forced_idrs_total,
            'device_family': entry.get('device_family'),
            'sampled_at': metrics.last_report_at,
        }


def _await_chain(task) -> str:
    """Onde a task está parada (arquivo:função:linha), sem dados da sessão. Nunca falha."""
    try:
        if task is None:
            return 'sem_tarefa'
        if task.done():
            return 'concluida'
        frames, waiting = [], task.get_coro()
        while waiting is not None and len(frames) < 12:
            frame = getattr(waiting, 'cr_frame', None)
            if frame is None:
                frames.append(type(waiting).__name__)
                break
            code = frame.f_code
            name = code.co_filename.replace('\\', '/').rsplit('/', 1)[-1]
            frames.append(f'{name}:{code.co_name}:{frame.f_lineno}')
            waiting = waiting.cr_await
        return '>'.join(frames) or 'indisponivel'
    except Exception:
        return 'indisponivel'


def _control_trace_for_link(link):
    """Opt-in only; bind evidence to this concrete Remote Play stream."""
    import os
    if os.environ.get('CONTROL_TRACE_ENABLED', 'false').lower() != 'true':
        return None
    controller = getattr(link, '_controller', None)
    if controller is None:
        controller = getattr(getattr(link, 'device', None), 'controller', None)
    stream = getattr(getattr(controller, '_session', None), 'stream', None)
    if stream is None:
        return None
    from pyremoteplay.control_trace import ControlTrace
    trace = ControlTrace.from_environment()
    if trace is not None:
        previous = getattr(stream, 'control_trace', None)
        if previous is not None:
            previous.close()
        stream.control_trace = trace
    return trace
