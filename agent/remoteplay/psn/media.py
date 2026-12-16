# SPDX-License-Identifier: AGPL-3.0-only
"""Mídia Remote Play em um socket previamente negociado pela PSN."""
from __future__ import annotations

import asyncio
import base64
import secrets
import time
from contextlib import asynccontextmanager

from pyremoteplay.const import Quality
from pyremoteplay.session import Session

from ..remote.control_probe import REQUEST, RESPONSE, control_probe_responder
from .play_session import RemotePlaySessionError


PS4_RESOLUTIONS = ('360p', '540p', '720p')
PS4_MEDIA_TIMEOUT_SECONDS = 30
MEDIA_WAKEUP_NOTICE_SECONDS = 10
DEFAULT_PSN_KBPS = int(Quality.MEDIUM)          # 6 Mbps: equilíbrio para a subida doméstica da casa do console


class MediaNegotiationError(RemotePlaySessionError):
    """Falha de abertura da mídia; permite repetir com perfil conservador."""


def stream_options(resolution: str | None, fps, bitrate_kbps, *, platform='PS4', ps5_1080p=False,
                   ps5_720p_high=False, ps5_fps60=False, n8_lab=False) -> dict:
    """Converte o cadastro do console nos parâmetros aceitos pelo PS4 (720p no máximo no PS4 comum)."""
    if platform == 'PS5':
        if n8_lab is True and (ps5_1080p is True or ps5_720p_high is True):
            return {'resolution': '1080p' if ps5_1080p is True else '720p', 'fps': 30, 'quality': 'high'}
        if ps5_1080p is True:
            return {'resolution': '1080p', 'fps': 30, 'quality': 'very_high'}
        return {'resolution': '720p', 'fps': 60 if ps5_fps60 is True else 30,
                'quality': 'high' if ps5_720p_high is True else 'medium'}
    if platform != 'PS4':
        raise ValueError('Plataforma de mídia inválida.')
    res = str(resolution or '720p').lower()
    res = res if res in PS4_RESOLUTIONS else '720p'
    try:
        fps = int(fps)
    except (TypeError, ValueError):
        fps = 30
    try:
        kbps = int(bitrate_kbps or 0)
    except (TypeError, ValueError):
        kbps = 0
    kbps = kbps or DEFAULT_PSN_KBPS
    presets = sorted(q for q in Quality if q is not Quality.DEFAULT)
    quality = next((q for q in reversed(presets) if q.value <= kbps), presets[0])
    return {'resolution': res, 'fps': fps if fps in (30, 60) else 30, 'quality': quality.name.lower()}


class _MediaTransport:
    def __init__(self, transport):
        self._transport = transport
        self._closed = False

    def is_closing(self):
        return self._closed or self._transport is None or self._transport.is_closing()

    def get_extra_info(self, name, default=None):
        if self._transport is None:
            return default
        return self._transport.get_extra_info(name, default)

    def sendto(self, data, endpoint):
        # Protocol.on_loop já executa no loop dono. O envio e suas exceções
        # precisam concluir antes de devolver o controle ao protocolo.
        if self.is_closing():
            raise ConnectionError('Transporte de mídia PSN fechado.')
        self._transport.sendto(data, endpoint)

    def close(self):
        # O contexto STUN/PSN é dono do socket.
        self._closed = True


@asynccontextmanager
async def open_ps4_media(udp, selected, own, remote, cipher, identifier, receiver, *,
                         resolution='720p', fps=30, quality='medium', timeout=None, platform='PS4', progress=None,
                         ps5_fps60=False):
    if platform not in ('PS4', 'PS5'):
        raise ValueError('Plataforma de mídia inválida.')
    if timeout is None:
        timeout = PS4_MEDIA_TIMEOUT_SECONDS if platform == 'PS4' else 10
    if platform == 'PS5':
        # Apenas as entradas explícitas das chaves locais (1080p ou 720p alta) são aceitas.
        options = stream_options(None, None, None, platform='PS5', ps5_1080p=resolution == '1080p',
                                 ps5_720p_high=quality == 'high', ps5_fps60=ps5_fps60 is True,
                                 n8_lab=getattr(receiver, 'n8_passthrough_lab_enabled', False) is True)
        resolution, fps, quality = options['resolution'], options['fps'], options['quality']
    # PS4 e PS5 usam o mesmo substituto quando o controle não fornece um ID válido.
    if not identifier:
        identifier = str(int(time.monotonic())).encode() + base64.b64encode(secrets.token_bytes(48))
    endpoint = selected['addr'], selected['port']
    session = Session(endpoint[0], {}, loop=asyncio.get_running_loop(), receiver=receiver,
                      resolution=resolution, fps=fps, quality=quality, codec='h264')
    executor = session._thread_executor
    transport = _MediaTransport(udp.transport)
    diagnostics = getattr(receiver, 'video_diagnostics', None)
    queue_snapshot = getattr(udp, 'take_peer_queue_snapshot', None)
    if (platform == 'PS5' and getattr(receiver, 'video_diagnostics_enabled', False) is True
            and diagnostics is not None and callable(queue_snapshot)):
        receiver.peer_queue_snapshot = queue_snapshot
        diagnostics.peer_queue_snapshot = queue_snapshot

    async def receive():
        try:
            while not session.is_stopped:
                # O dispatcher STUN recebe connection_lost, não o Protocol de
                # mídia. Sua fila pode continuar vazia após a perda do socket.
                if transport.is_closing():
                    raise ConnectionError('Transporte de mídia PSN fechado.')
                try:
                    data, source = await asyncio.wait_for(udp.receive_peer_packet(), .25)
                except TimeoutError:
                    continue
                if session.is_stopped:
                    return
                if source != endpoint or not data:
                    continue
                if len(data) == 88 and data[:4] in (REQUEST, RESPONSE):
                    respond(data, source)
                else:
                    session.stream.handle(data)
        except Exception:
            # Não expor payloads ou detalhes de socket no diagnóstico público.
            session.error = 'Queda de conexão Remote Play: transporte de mídia PSN indisponível.'
            session.stop()

    reader = None
    try:
        respond = control_probe_responder(udp, own, remote, selected)
        kwargs = {'host_type': platform} if platform == 'PS5' else {}
        await session.start_negotiated_stream(transport, endpoint, cipher, identifier, **kwargs)
        reader = asyncio.create_task(receive())
        waiting_since = time.monotonic()
        wakeup_notified = False
        async with asyncio.timeout(timeout):
            while receiver.latest_video is None:
                if session.is_stopped or reader.done():
                    raise MediaNegotiationError(session.error or 'O canal de mídia foi encerrado.')
                # O controle já confirmou a entrada do console. Ao acordar do
                # repouso, ele pode demorar mais para começar a enviar imagem.
                if (platform == 'PS4' and not wakeup_notified
                        and time.monotonic() - waiting_since >= MEDIA_WAKEUP_NOTICE_SECONDS):
                    wakeup_notified = True
                    if progress:
                        progress('media_waiting', 'Console ligado, sem vídeo (aguardando imagem).')
                await asyncio.sleep(0.05)
            if platform == 'PS5':
                if progress:
                    progress('media_video', 'Vídeo H.264 decodificado.')
                while not receiver.audio_snapshot():
                    if session.is_stopped or reader.done():
                        raise MediaNegotiationError('Canal encerrado antes do áudio.')
                    await asyncio.sleep(0.05)
                if progress:
                    progress('media_audio', 'Áudio decodificado recebido.')
        yield session
    except TimeoutError as exc:
        message = ('Vídeo e áudio não foram decodificados dentro do prazo.' if platform == 'PS5'
                   else 'Console ligado, sem vídeo (aguardando imagem): nenhum quadro foi decodificado '
                        'pelo canal de mídia dentro do prazo, mesmo após aguardar o despertar do console.')
        raise MediaNegotiationError(message) from exc
    finally:
        if queue_snapshot is not None and getattr(receiver, 'peer_queue_snapshot', None) is queue_snapshot:
            receiver.peer_queue_snapshot = None
            observer = getattr(receiver, 'video_diagnostics', None)
            if observer is not None:
                observer.peer_queue_snapshot = None
            if diagnostics is not None:
                diagnostics.peer_queue_snapshot = None
        if reader:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        session.stop()
        transport.close()
        # Workers podem aguardar Protocol.on_loop: nunca fazer join no loop dono.
        await asyncio.to_thread(executor.shutdown, wait=True)
