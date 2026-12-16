# SPDX-License-Identifier: AGPL-3.0-only
"""RFC 5389 STUN Binding sobre sockets UDP reais.

Adaptado conceitualmente de chiaki-ng/lib/src/remote/stun.h.
A verificação do transaction ID impede aceitar respostas de outros testes.
STUN descobre endereço externo; **não** conclui sozinho o holepunch PSN.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import secrets
import socket
import struct
import threading
from dataclasses import dataclass

COOKIE = 0x2112A442
REQUEST = 0x0001
RESPONSE = 0x0101
XOR_MAPPED_ADDRESS = 0x0020
MAPPED_ADDRESS = 0x0001
STUN_SERVERS = (
    ('stun.moonlight-stream.org', 3478),
    ('stun.l.google.com', 19302),
    ('stun1.l.google.com', 19302),
    ('stun2.l.google.com', 19302),
    ('stun3.l.google.com', 19302),
)


@dataclass(frozen=True)
class Mapping:
    address: str
    port: int
    server: str
    local_port: int


def classify_nat(mappings) -> str:
    """Indício de mapeamento dependente do destino, nunca prova de CGNAT."""
    if len({m.server for m in mappings}) < 2 or len({m.local_port for m in mappings}) != 1:
        return 'unknown'
    return 'symmetric' if len({(m.address, m.port) for m in mappings}) > 1 else 'stable'


def make_binding_request(txid: bytes | None = None) -> tuple[bytes, bytes]:
    txid = txid or secrets.token_bytes(12)
    if len(txid) != 12:
        raise ValueError('ID STUN deve conter 12 bytes.')
    return struct.pack('!HHI12s', REQUEST, 0, COOKIE, txid), txid


def parse_binding_response(packet: bytes, txid: bytes) -> tuple[str, int]:
    if len(packet) < 20 or len(txid) != 12:
        raise ValueError('Resposta STUN truncada.')
    typ, size, cookie, received_txid = struct.unpack_from('!HHI12s', packet)
    if typ != RESPONSE or cookie != COOKIE or received_txid != txid or size % 4 or 20 + size > len(packet):
        raise ValueError('Resposta STUN inválida ou pertence a outra solicitação.')
    pos = 20
    chosen = None
    while pos + 4 <= 20 + size:
        attr, n = struct.unpack_from('!HH', packet, pos)
        pos += 4
        if pos + n > 20 + size:
            raise ValueError('Atributo STUN truncado.')
        raw = packet[pos:pos+n]
        pos += (n + 3) & ~3
        if attr not in (XOR_MAPPED_ADDRESS, MAPPED_ADDRESS) or n < 8 or raw[0] != 0:
            continue
        family = raw[1]
        length = 4 if family == 1 else 16 if family == 2 else 0
        if not length or n < 4 + length:
            continue
        port = struct.unpack_from('!H', raw, 2)[0]
        ip = raw[4:4+length]
        if attr == XOR_MAPPED_ADDRESS:
            port ^= COOKIE >> 16
            key = struct.pack('!I', COOKIE) + txid
            ip = bytes(a ^ b for a, b in zip(ip, key))
        if not port:
            continue
        found = str(ipaddress.ip_address(ip)), port
        if attr == XOR_MAPPED_ADDRESS:
            return found
        chosen = found
    if chosen:
        return chosen
    raise ValueError('Resposta STUN sem endereço mapeado.')


# O mesmo socket recebe a mídia do PS4 depois do furo. Fila curta e descarte do pacote MAIS ANTIGO: se a
# decodificação atrasar, o vídeo perde um pedaço e volta ao tempo real, em vez de acumular segundos de atraso
# (com fila grande a imagem do agente congelava enquanto o console seguia respondendo).
PEER_QUEUE_SIZE = 128


def resolve_peer_queue_size(value):
    if type(value) is int and (value == 0 or 128 <= value <= 8192):
        return value
    logging.getLogger(__name__).warning('peer_queue_size')
    return 0


class _Dispatcher(asyncio.DatagramProtocol):
    def __init__(self, *, peer_queue_size=0, diagnostics=False):
        self.pending: dict[bytes, asyncio.Future] = {}
        requested = resolve_peer_queue_size(peer_queue_size)
        self.peer_packets = asyncio.Queue(maxsize=requested or PEER_QUEUE_SIZE)
        self.dropped = 0
        self._metrics_lock = threading.Lock() if diagnostics is True else None
        self._depth_max = self._previous_dropped = 0
        if requested:
            logging.getLogger(__name__).info('peer_queue aplicado pedido=%s', requested)

    def take_peer_queue_snapshot(self):
        if self._metrics_lock is None:
            return None
        with self._metrics_lock:
            reset = self.dropped < self._previous_dropped
            row = dict(capacity=self.peer_packets.maxsize, depth_max=self._depth_max,
                       dropped_total=self.dropped,
                       dropped_delta=None if reset else self.dropped - self._previous_dropped,
                       status='counter_reset_or_wrap' if reset else 'ok')
            self._previous_dropped = self.dropped
            self._depth_max = self.peer_packets.qsize()
            return row

    def _put_peer(self, data, addr):
        if self.peer_packets.full():
            self.peer_packets.get_nowait()          # descarta o mais antigo
            self.dropped += 1  # Python int: não dá wrap em 32/64 bits.
            if self.dropped in (1, 100) or self.dropped % 1000 == 0:
                logging.getLogger(__name__).warning('Fila UDP do console cheia: %d pacote(s) antigo(s) descartado(s).', self.dropped)
        self.peer_packets.put_nowait((data, addr))

    def datagram_received(self, data: bytes, addr):
        if len(data) < 20 or data[4:8] != struct.pack('!I', COOKIE):
            if self._metrics_lock is None:
                self._put_peer(data, addr)
            else:
                with self._metrics_lock:
                    self._put_peer(data, addr)
                    self._depth_max = max(self._depth_max, self.peer_packets.qsize())
            return
        txid = data[8:20]
        future = self.pending.get(txid)
        if future and not future.done():
            try:
                future.set_result(parse_binding_response(data, txid))
            except ValueError:
                pass

    def error_received(self, exc):
        # Um servidor pode falhar sem abortar outros probes em andamento.
        pass


class StunClient:
    """Várias probes usando UM socket: a porta NAT observada é a mesma.

    O socket permanece aberto durante o uso do cliente. O chamador deve concluir
    a seleção de candidatos e o punch antes de fechar o recurso.
    """
    def __init__(self, sock: socket.socket | None = None, *, local_address='0.0.0.0',
                 peer_queue_size=0, diagnostics=False):
        self._socket = sock
        self._own = sock is None
        self.transport = None
        self._protocol = None
        self.local_address = local_address
        self._peer_queue_size = peer_queue_size
        self._peer_diagnostics = diagnostics

    def _make_dispatcher(self):
        return _Dispatcher(peer_queue_size=self._peer_queue_size, diagnostics=self._peer_diagnostics)

    def take_peer_queue_snapshot(self):
        return self._protocol.take_peer_queue_snapshot() if self._protocol else None

    async def __aenter__(self):
        sock = self._socket
        if sock is None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
            try:
                sock.bind((self.local_address, 0))
            except BaseException:
                sock.close()
                raise
        sock.setblocking(False)
        loop = asyncio.get_running_loop()
        try:
            self.transport, self._protocol = await loop.create_datagram_endpoint(self._make_dispatcher, sock=sock)
        except BaseException:
            sock.close()
            raise
        self._socket = sock
        return self

    async def __aexit__(self, *_):
        if self.transport:
            self.transport.close()
            self.transport = None

    @property
    def local_port(self) -> int:
        return self._socket.getsockname()[1]

    async def receive_peer_packet(self):
        return await self._protocol.peer_packets.get()

    @property
    def dropped(self) -> int:
        return self._protocol.dropped if self._protocol else 0

    async def probe(self, server: str, port: int = 3478, timeout: float = 1.5) -> Mapping:
        if not self.transport:
            raise RuntimeError('Abra StunClient em async with.')
        loop = asyncio.get_running_loop()
        results = await asyncio.wait_for(loop.getaddrinfo(server, port, family=socket.AF_INET,
                                                           type=socket.SOCK_DGRAM), timeout)
        if not results:
            raise OSError('Servidor STUN sem endereço IPv4.')
        packet, txid = make_binding_request()
        fut = loop.create_future()
        self._protocol.pending[txid] = fut
        try:
            self.transport.sendto(packet, results[0][4])
            address, mapped_port = await asyncio.wait_for(fut, timeout)
            return Mapping(address, mapped_port, f'{results[0][4][0]}:{results[0][4][1]}', self.local_port)
        finally:
            self._protocol.pending.pop(txid, None)

    async def probe_many(self, servers=STUN_SERVERS, timeout: float = 1.5) -> tuple[Mapping, ...]:
        async def one(s):
            try:
                return await self.probe(s[0], s[1], timeout=timeout)
            except (OSError, ValueError, asyncio.TimeoutError):
                return None
        mappings = await asyncio.gather(*(one(server) for server in servers))
        valid = tuple(mapping for mapping in mappings if mapping is not None)
        if not valid:
            raise TimeoutError('Nenhum servidor STUN respondeu. Verifique rede, firewall ou UDP.')
        return valid
