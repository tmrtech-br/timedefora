# SPDX-License-Identifier: AGPL-3.0-only
"""Abertura da sessão Remote Play no mesmo canal RUDP do registro PSN."""
from __future__ import annotations

import base64
import ipaddress
import secrets
import struct
import asyncio
import logging
from collections import deque

from pyremoteplay.const import OS_TYPE, USER_AGENT
from pyremoteplay.crypt import SessionCipher
from pyremoteplay.session import _gen_did, _get_aes_key, _get_rp_nonce, _get_session_headers
from .profiles import profile_for
from remoteplay import couch

_LOGGER = logging.getLogger(__name__)


class RemotePlaySessionError(ConnectionError):
    console_code: int | None = None  # RP-Application-Reason da recusa, quando o console informa


class RemotePlayRefusal(RemotePlaySessionError):
    """Recusa HTTP com mensagem construída localmente a partir de dados conhecidos."""


def _refusal(platform: str, what: str, response) -> RemotePlaySessionError:
    from consoleagent.connection_errors import explain
    try:
        code = int(response.headers.get('rp-application-reason', ''), 16)
    except ValueError:
        code = None
    message = f'O {platform} recusou {what} (HTTP {response.status}).'
    info = explain(code)
    if info:
        message += f" {info['causa']} {info['acao']}"
    elif code is not None:
        message += f' Código 0x{code:08X}.'
    error = RemotePlayRefusal(message)
    error.console_code = code
    return error


async def initialize_ps4_session(channel, registration, *, platform='PS4') -> bytes:
    profile = profile_for(platform)
    address, port = channel.peer
    host = ipaddress.IPv4Address(address)
    request = (
        f'GET {profile.path("init")} HTTP/1.1\r\n'
        f'Host: {host}:{port}\r\nUser-Agent: {USER_AGENT}\r\n'
        'Connection: close\r\nContent-Length: 0\r\n'
        f'RP-Registkey: {registration.registration_key.hex()}\r\nRp-Version: {profile.version}\r\n\r\n'
    ).encode('ascii')
    try:
        counter = await channel.negotiate_cookie()
        response = await channel.request_session(counter, request, timeout=1.5)
        await channel.finish_exchange(response.remote_counter)
    except OSError as exc:
        raise RemotePlaySessionError(f'O {platform} não respondeu à abertura da sessão Remote Play pelo RUDP.') from exc
    if response.status != 200:
        raise _refusal(platform, 'a abertura da sessão Remote Play', response)
    try:
        nonce = base64.b64decode(response.headers.get('rp-nonce', ''), validate=True)
    except ValueError as exc:
        raise RemotePlaySessionError(f'O {platform} retornou um nonce Remote Play inválido.') from exc
    if len(nonce) != 16:
        raise RemotePlaySessionError(f'O {platform} não retornou um nonce Remote Play de 16 bytes.')
    return nonce


async def authenticate_ps4_control(channel, registration, nonce: bytes, *, platform='PS4'):
    profile = profile_for(platform)
    if len(nonce) != 16 or len(registration.session_key) != 16:
        raise RemotePlaySessionError('Contexto de autenticação Remote Play inválido.')
    address, port = channel.peer
    cipher = SessionCipher(platform, _get_aes_key(platform, nonce, registration.session_key),
                           _get_rp_nonce(platform, nonce))
    auth, did, os_type, bitrate = (
        base64.b64encode(cipher.encrypt(value)).decode('ascii')
        for value in (registration.registration_key.ljust(16, b'\0'), _gen_did(),
                      OS_TYPE.encode('ascii') + b'\0', bytes(4))
    )
    streaming_type = ''
    if platform == 'PS5':
        streaming_type = base64.b64encode(cipher.encrypt(struct.pack('<I', 1))).decode('ascii')
    headers = _get_session_headers(platform, address, auth, did, os_type, bitrate, streaming_type)
    if platform == 'PS5':
        headers['RP-PadProcNo'] = '3'
        # chiaki-ng ctrl_connect: avanço adicional PS5 sobre RUDP após os cabeçalhos.
        cipher.encrypt(b'')
    headers['Host'] = f'{address}:{port}'
    request = (f'GET {profile.path("ctrl")} HTTP/1.1\r\n' +
               ''.join(f'{key}: {value}\r\n' for key, value in headers.items()) + '\r\n').encode('ascii')
    try:
        counter = await channel.negotiate_cookie()
        response = await channel.request_session(counter, request, timeout=1.5)
        await channel.send_ack(response.remote_counter)
    except OSError as exc:
        raise RemotePlaySessionError(f'O {platform} não respondeu à autenticação do canal de controle.') from exc
    if response.status != 200:
        raise _refusal(platform, 'a autenticação do controle', response)
    server_type = response.headers.get('rp-server-type')
    if server_type:
        try:
            encrypted_type = base64.b64decode(server_type, validate=True)
            if len(encrypted_type) == 16:
                cipher.decrypt(encrypted_type)
        except ValueError:
            pass
    return cipher, response.body


class Ps4Control:
    couch_replies = None  # ausente ou não habilitado equivale a solo
    seat_accepted = False
    _join_pending = False
    _join_uncertain = False
    _leave_pending = False
    platform = 'PS4'  # quem abre a conexão informa a plataforma real

    def __init__(self, channel, cipher, initial: bytes):
        self.channel = channel
        self.cipher = cipher
        self.frame = initial
        self.identifier = None
        self.switched = asyncio.Event()
        self.error = None
        self._seen = deque(maxlen=128)
        self.couch_replies = None  # habilitado explicitamente apenas para PS5
        self._join_pending = False
        self._join_uncertain = False
        self._leave_pending = False
        self.seat_accepted = False
        self._reader = asyncio.create_task(self._read())

    async def _read(self):
        try:
            while True:
                await self._consume()
                try:
                    packet = await self.channel.recv(timeout=5)
                except TimeoutError:
                    await self._send_quiet(struct.pack('!IH2x', 0, 0xfe))      # heartbeat
                    continue
                subtype = packet.type >> 8
                if subtype == 0xc0:
                    raise RemotePlaySessionError(f'O {self.platform} encerrou o canal de controle.')
                if subtype in (0x24, 0x20) or packet.remote_counter is None:
                    continue
                await self.channel.send_ack(packet.remote_counter)
                offset = {0x02: 2, 0x12: 8, 0x26: 6, 0x36: 2}.get(subtype, 4)
                decoded = packet.payload[offset:]
                if (len(decoded) >= 8 and struct.unpack_from('!I', decoded)[0] == len(decoded) - 8
                        and packet.remote_counter not in self._seen):
                    self._seen.append(packet.remote_counter)
                    self.frame += decoded
        except (OSError, ValueError) as exc:
            self.seat_accepted = False
            self._join_pending = False
            self.error = exc
            self.switched.set()

    async def _consume(self):
        while len(self.frame) >= 8:
            size, kind = struct.unpack_from('!IH', self.frame)
            if size > len(self.frame) - 8:
                return
            data, self.frame = self.frame[8:8 + size], self.frame[8 + size:]
            if data:
                data = self.cipher.decrypt(data)
            if self.couch_replies is not None and kind in couch.INCOMING:
                reply = couch.parse(kind, data)
                if reply is None:
                    _LOGGER.warning("Resposta de assento malformada: tipo=0x%04x tamanho=%d", kind, len(data))
                else:
                    queued = False
                    try:
                        self.couch_replies.put_nowait(reply)
                        queued = True
                    except asyncio.QueueFull:
                        _LOGGER.warning("Fila de assento cheia: tipo=0x%04x tamanho=%d", kind, len(data))
                    if reply.seat == 1:
                        if reply.kind == couch.JOIN_PS5_REPLY and self._join_pending:
                            self._join_pending = False
                            self.seat_accepted = queued and reply.status == 0
                        elif reply.kind in (couch.DROPPED, couch.LEAVE_REPLY, couch.NEED_PASSCODE, couch.UNRESOLVED):
                            self.seat_accepted = False
                            self._join_pending = False
            if kind == 0x33:
                identifier = data[1:].strip(b'\0')
                if 24 <= len(identifier) <= 79 and identifier.isalnum():
                    self.identifier = identifier
            if kind == 0xfe:
                await self._send_quiet(struct.pack('!IH2x', 0, 0x1fe))
            if kind == 0x34:
                self.switched.set()
            if kind == 0x4:
                raise RemotePlaySessionError(f'O {self.platform} solicitou um PIN de login para o canal de controle.')

    def enable_couch(self):
        if self.platform != "PS5":
            raise RemotePlaySessionError("Multiplayer disponível somente no PS5.")
        if self.couch_replies is None:
            self.couch_replies = asyncio.Queue(maxsize=128)
        return self.couch_replies

    async def send_couch(self, kind, payload):
        if self.platform != "PS5" or self.couch_replies is None:
            raise RemotePlaySessionError("Multiplayer não habilitado.")
        if kind not in (couch.JOIN_PS5, couch.LEAVE):
            raise ValueError("Mensagem de assento não suportada")
        if kind == couch.JOIN_PS5:
            if len(payload) != 16 or payload[8] != 1:
                raise ValueError("Pedido deve ser para o assento 1")
            if self._join_uncertain or self._join_pending or self._leave_pending or self.seat_accepted:
                raise RemotePlaySessionError("Assento já solicitado ou aceito.")
        elif payload != b"\x01":
            raise ValueError("Saída deve ser para o assento 1")
        channel = self.channel
        if channel.closed or channel.transport is None:
            raise ConnectionError("Canal de controle fechado.")
        if len(channel._pending) >= 16:
            raise BufferError("Fila RUDP cheia; nada foi cifrado.")
        # Não há suspensão entre a verificação, a cifragem e a inserção na fila.
        if kind == couch.JOIN_PS5:
            self._join_pending = True
        else:
            # Bloqueia entradas antes do primeiro await, inclusive durante o envio.
            self.seat_accepted = False
            self._join_pending = False
        try:
            await channel.send_ctrl(couch.frame(kind, self.cipher.encrypt(payload)))
        except BaseException:
            # Depois de cifrar não se pode reutilizar o canal com contador incerto.
            self._join_pending = False
            self._join_uncertain = True
            await self.channel.close()
            await self.close()
            raise

    async def request_guest(self, account_id, timeout):
        """Solicita uma vez; resposta atrasada nunca autoriza outro pedido no canal."""
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout < float('inf'):
            raise ValueError('Prazo de assento inválido.')
        queue = self.enable_couch()
        if not queue.empty():
            self._join_uncertain = True
            raise RemotePlaySessionError('Estado anterior do assento é incerto.')
        await self.send_couch(*couch.user_join(1, account_id))
        try:
            async with asyncio.timeout(timeout):
                while True:
                    receive = asyncio.create_task(queue.get())
                    try:
                        done, _ = await asyncio.wait((receive, self._reader), return_when=asyncio.FIRST_COMPLETED)
                        if self._reader in done:
                            raise RemotePlaySessionError('Leitor do assento encerrado.')
                        reply = receive.result()
                    finally:
                        if not receive.done():
                            receive.cancel()
                            await asyncio.gather(receive, return_exceptions=True)
                    if reply.seat == 1 and reply.kind == couch.JOIN_PS5_REPLY:
                        if reply.status == 0 and self.seat_accepted:
                            return
                        raise RemotePlaySessionError('Segundo assento recusado.')
                    if reply.seat == 1 and reply.kind in (couch.DROPPED, couch.NEED_PASSCODE, couch.UNRESOLVED):
                        raise RemotePlaySessionError('Segundo assento indisponível.')
        except BaseException:
            self._join_pending = False
            self.seat_accepted = False
            self._join_uncertain = True
            raise

    async def leave_guest(self, timeout, *, allow_lost=False):
        """Retira o assento; ausência de confirmação torna o canal indisponível."""
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout < float('inf'):
            raise ValueError('Prazo de saída inválido.')
        if (self.couch_replies is None or self._join_uncertain or self._join_pending or self._leave_pending
                or (not self.seat_accepted and not (allow_lost is True and not self._reader.done()))):
            raise RemotePlaySessionError('Estado do assento não permite saída confirmada.')
        self._leave_pending = True
        try:
            if not self.couch_replies.empty():
                raise RemotePlaySessionError('Há respostas anteriores não processadas.')
            await self.send_couch(*couch.pad_leave(1))
            async with asyncio.timeout(timeout):
                while True:
                    receive = asyncio.create_task(self.couch_replies.get())
                    try:
                        done, _ = await asyncio.wait((receive, self._reader), return_when=asyncio.FIRST_COMPLETED)
                        if self._reader in done:
                            raise RemotePlaySessionError('Leitor do assento encerrado.')
                        reply = receive.result()
                    finally:
                        if not receive.done():
                            receive.cancel()
                            await asyncio.gather(receive, return_exceptions=True)
                    if reply.seat == 1:
                        if reply.kind == couch.LEAVE_REPLY and reply.status == 0:
                            return
                        raise RemotePlaySessionError('Saída do assento não confirmada.')
        except BaseException:
            self.seat_accepted = False
            self._join_pending = False
            self._join_uncertain = True
            raise
        finally:
            self._leave_pending = False

    async def wait_guest_loss(self):
        """Aguarda perda do assento ou do leitor sem bloquear o loop de controle."""
        if self.couch_replies is None:
            raise RemotePlaySessionError('Multiplayer não habilitado.')
        while True:
            if not self.seat_accepted:
                try:
                    pending = self.couch_replies.get_nowait()
                except asyncio.QueueEmpty:
                    return 'reader_lost'
                return 'seat_dropped' if pending.seat == 1 and pending.kind == couch.DROPPED else 'seat_lost'
            receive = asyncio.create_task(self.couch_replies.get())
            try:
                done, _ = await asyncio.wait((receive, self._reader), return_when=asyncio.FIRST_COMPLETED)
                if self._reader in done:
                    self.seat_accepted = False
                    return 'reader_lost'
                reply = receive.result()
            finally:
                if not receive.done():
                    receive.cancel()
                    await asyncio.gather(receive, return_exceptions=True)
            if reply.seat == 1 and reply.kind in (couch.DROPPED, couch.LEAVE_REPLY,
                                                   couch.NEED_PASSCODE, couch.UNRESOLVED):
                self.seat_accepted = False
                return 'seat_dropped' if reply.kind == couch.DROPPED else 'seat_lost'

    async def _send_quiet(self, payload: bytes):
        """Heartbeat e respostas automáticas: fila RUDP cheia (console sem confirmar) não pode matar o leitor."""
        try:
            await self.channel.send_ctrl(payload)
        except BufferError:
            pass

    async def standby(self, timeout=3.0) -> bool:
        """Pede ao PS4 para entrar em repouso (mensagem STANDBY 0x50 do Remote Play, sem conteúdo)."""
        try:
            await asyncio.wait_for(self.channel.send_ctrl(struct.pack('!IH2x', 0, 0x50), wait_ack=True), timeout)
            return True
        except (TimeoutError, BufferError, OSError):
            return False

    async def switch_to_media(self, timeout=6):
        await self.channel.send_ctrl(struct.pack('!IH2x', 16, 0x0d) + secrets.token_bytes(16))
        try:
            await asyncio.wait_for(self.switched.wait(), timeout)
        except TimeoutError as exc:
            raise RemotePlaySessionError(f'O {self.platform} não confirmou a transição para a mídia.') from exc
        if self.error is not None:
            raise RemotePlaySessionError(str(self.error)) from self.error

    async def close(self):
        self.seat_accepted = False
        self._join_pending = False
        self._reader.cancel()
        await asyncio.gather(self._reader, return_exceptions=True)
