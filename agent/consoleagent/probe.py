"""Card 422: prova de conexão direta navegador ↔ PC do agente, antes do pagamento.

Peer descartável, só com canal de dados e só com STUN. Não toca no hub de vídeo:
quem está jogando no console não é afetado.
"""
import asyncio
import logging

from .dtls_compat import ensure_dtls12

MAX_MESSAGE = 64
log = logging.getLogger(__name__)


def strip_relay_candidates(sdp: str) -> str:
    """Candidato de relé na oferta faria o teste passar sem conexão direta."""
    return ''.join(line for line in sdp.splitlines(keepends=True)
                   if not (line.startswith('a=candidate:') and ' typ relay' in line))


def _stun_only(servers: list) -> list:
    urls = []
    for server in servers or []:
        value = server.get('urls') if isinstance(server, dict) else None
        for url in [value] if isinstance(value, str) else value or []:
            if isinstance(url, str) and url.startswith('stun:'):
                urls.append(url)
    return urls


def _offer_summary(sdp: str) -> str:
    """Só contagens dos candidatos do navegador: nenhum endereço vai para o log."""
    lines = [line for line in sdp.splitlines() if line.startswith('a=candidate:')]
    kinds = ' '.join(f'{kind}={sum(f" typ {kind}" in line for line in lines)}' for kind in ('host', 'srflx', 'relay'))
    return f'{kinds} mdns={sum(".local " in line for line in lines)}'


def _log_unconfirmed(entry: dict) -> None:
    pc = entry['pc']
    dtls = getattr(getattr(getattr(pc, 'sctp', None), 'transport', None), 'state', '?')
    log.warning('Teste de conexão direta sem confirmação: ice=%s dtls=%s conexão=%s candidatos do navegador: %s',
                getattr(pc, 'iceConnectionState', '?'), dtls, getattr(pc, 'connectionState', '?'), entry['offer'])


class DirectProbes:
    def __init__(self, ice_servers: list, *, cap: int = 8, ttl: float = 30.0, peer_factory=None):
        self.ice_servers = ice_servers
        self.cap = cap
        self.ttl = ttl
        self.peer_factory = peer_factory
        self.peers: dict[str, dict] = {}

    async def offer(self, probe_id: str, sdp: str) -> str:
        from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
        await self.close(probe_id)
        if len(self.peers) >= self.cap:
            raise OverflowError('Muitos testes simultâneos.')
        ensure_dtls12()  # Pode ser o primeiro peer do processo (card 341): sem isso o DTLS não fecha.
        stun = _stun_only(self.ice_servers)
        pc = (self.peer_factory or RTCPeerConnection)(
            RTCConfiguration(iceServers=[RTCIceServer(urls=stun)] if stun else []))
        entry = self.peers[probe_id] = {'pc': pc, 'received': None, 'timer': None,
                                         'offer': _offer_summary(sdp), 'answered': False}

        @pc.on('datachannel')
        def on_channel(channel):
            @channel.on('message')
            def on_message(message):
                # Uma mensagem só chega com o caminho ICE de pé.
                if isinstance(message, str) and len(message) <= MAX_MESSAGE:
                    entry['received'] = message

        loop = asyncio.get_running_loop()
        entry['timer'] = loop.call_later(self.ttl, lambda: loop.create_task(self.close(probe_id, entry)))
        try:
            await pc.setRemoteDescription(RTCSessionDescription(strip_relay_candidates(sdp), 'offer'))
            await pc.setLocalDescription(await pc.createAnswer())
        except BaseException:
            await self.close(probe_id, entry)
            raise
        entry['answered'] = True
        return pc.localDescription.sdp

    def status(self, probe_id: str) -> dict:
        received = (self.peers.get(probe_id) or {}).get('received')
        return {'connected': received is not None, 'received': received}

    async def close(self, probe_id: str, only: dict | None = None) -> None:
        entry = self.peers.get(probe_id)
        if entry is None or (only is not None and entry is not only):
            return
        del self.peers[probe_id]
        if entry['timer']:
            entry['timer'].cancel()
        if entry['answered'] and entry['received'] is None:
            _log_unconfirmed(entry)
        await entry['pc'].close()

    async def close_all(self) -> None:
        for probe_id in list(self.peers):
            await self.close(probe_id)
