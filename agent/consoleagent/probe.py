"""Card 422: prova de conexão direta navegador ↔ PC do agente, antes do pagamento.

Peer descartável, só com canal de dados e só com STUN. Não toca no hub de vídeo:
quem está jogando no console não é afetado.
"""
import asyncio
import ipaddress
import logging
from collections import Counter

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


def _sdp_candidates(sdp: str):
    """(tipo, endereço) de cada candidato. O endereço só serve para comparar, nunca vai para o log."""
    for line in (sdp or '').splitlines():
        fields = line.split()
        if line.startswith('a=candidate:') and len(fields) >= 8 and fields[6] == 'typ':
            kind, address = fields[7], fields[4]
            yield 'mdns' if kind == 'host' and address.lower().endswith('.local') else kind, address


def _label(kind: str, address: str) -> str:
    if kind not in ('host', 'srflx', 'prflx', 'relay', 'mdns'):
        kind = 'outro'
    return kind if kind == 'mdns' else f"{kind}/{'ipv6' if ':' in address else 'ipv4'}"


def candidate_summary(sdp: str) -> dict:
    return dict(sorted(Counter(_label(kind, address) for kind, address in _sdp_candidates(sdp)).items()))


def _networks(sdp: str) -> tuple[set, set]:
    """IPv4 público (srflx) e prefixos /64 de IPv6 global."""
    public, prefixes = set(), set()
    for kind, address in _sdp_candidates(sdp):
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            continue
        if ip.version == 4 and kind == 'srflx':
            public.add(ip)
        elif ip.version == 6 and kind in ('host', 'srflx') and not (ip.is_link_local or ip.is_loopback):
            prefixes.add(int(ip) >> 64)
    return public, prefixes


def same_network(browser_sdp: str, agent_sdp: str) -> dict:
    return {name: 'indeterminado' if not (a and b) else 'sim' if a & b else 'não'
            for name, a, b in zip(('mesmo_ipv4_publico', 'mesmo_prefixo_ipv6'),
                                  _networks(browser_sdp), _networks(agent_sdp))}


def _connection(pc):
    # aiortc/aioice fixos: não há API pública para os pares ICE.
    return getattr(getattr(getattr(getattr(pc, 'sctp', None), 'transport', None), 'transport', None),
                   '_connection', None)


def _count_browser_checks(entry: dict) -> None:
    """Conta pedidos STUN vindos do navegador: zero = os pacotes dele não chegam a este PC."""
    connection = _connection(entry['pc'])
    original = getattr(connection, 'request_received', None)
    if original is None:
        return
    entry['checks'] = 0

    def counted(*args):
        entry['checks'] += 1
        return original(*args)

    connection.request_received = counted


def _pair_summary(pc) -> dict:
    result = {}
    for pair in getattr(_connection(pc), '_check_list', ()):
        local, remote = pair.local_candidate, pair.remote_candidate
        key = f'{_label(local.type, local.host)}->{_label(remote.type, remote.host)}'
        row = result.setdefault(key, {'pares': 0, 'enviados': 0, 'respostas': 0, 'sucesso': 0})
        row['pares'] += 1
        row['enviados'] += getattr(pair.stats, 'requests_sent', 0)
        row['respostas'] += getattr(pair.stats, 'responses_received', 0)
        row['sucesso'] += pair.state.name == 'SUCCEEDED'
    return result


def _log_unconfirmed(entry: dict) -> None:
    pc = entry['pc']
    dtls = getattr(getattr(getattr(pc, 'sctp', None), 'transport', None), 'state', '?')
    agent_sdp = getattr(getattr(pc, 'localDescription', None), 'sdp', '')
    try:
        pairs = _pair_summary(pc)
    except (AttributeError, TypeError):
        pairs = 'indisponível'  # diagnóstico nunca impede o fechamento
    log.warning('Teste de conexão direta sem confirmação: ice=%s dtls=%s conexão=%s pedidos do navegador '
                'recebidos=%s navegador=%s agente=%s rede=%s pares=%s',
                getattr(pc, 'iceConnectionState', '?'), dtls, getattr(pc, 'connectionState', '?'),
                entry.get('checks', '?'), candidate_summary(entry['offer']), candidate_summary(agent_sdp),
                same_network(entry['offer'], agent_sdp), pairs)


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
                                         'offer': sdp, 'answered': False}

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
            _count_browser_checks(entry)  # antes da resposta: é nela que o ICE começa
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
