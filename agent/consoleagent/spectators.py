"""MEL-0133 video-only distribution. Never opens a Remote Play connection.

The explicit release gate is independent of backend flags. A live source still
requires raw PS5 frames and an authorized lease. Trusted current screen samples
are required unless the backend explicitly disables screen protection.
Finite OCR heuristics are not proof that every sensitive screen is excluded.
"""
import asyncio
import math
import time
import logging

from .webrtc import connection_ice_servers, _private_turn_transport

log = logging.getLogger('consoleagent.spectators')

REVIEW_APPROVED = True  # Owner-authorized release; no config/env bypass.


def lease_seconds(lease_ms):
    if type(lease_ms) is not int or not 0<lease_ms<=2000:
        raise ValueError('Relative spectator lease must be 1..2000 ms')
    return lease_ms/1000


def candidate_types(description):
    """Só tipos (host/srflx/relay/mdns) para diagnóstico; nunca IP, porta ou credencial."""
    counts = {}
    for line in (getattr(description, 'sdp', '') or '').splitlines():
        if line.startswith('a=candidate:'):
            parts = line.split()
            kind = parts[7] if len(parts) > 7 and parts[6] == 'typ' else '?'
            if kind == 'host' and parts[4].endswith('.local'):
                kind = 'mdns'
            counts[kind] = counts.get(kind, 0) + 1
    return counts


class PeerLease:
    """Negotiation never authorizes media; first renew starts the short lease."""
    def __init__(self,*,clock=time.monotonic):
        self.clock=clock
        self.expires=clock()+10
        self.negotiating=True

    def valid(self):
        return self.clock()<self.expires

    def media_allowed(self):
        return not self.negotiating and self.valid()

    def renew_ms(self,duration):
        seconds=lease_seconds(duration)
        if not self.valid():
            raise PermissionError('Expired spectator lease')
        self.negotiating=False
        self.expires=self.clock()+seconds


def validate_offer(offer):
    if not isinstance(offer, dict) or offer.get('type') != 'offer':
        raise ValueError('Invalid spectator offer')
    sdp = offer.get('sdp')
    if not isinstance(sdp, str) or len(sdp) > 32768:
        raise ValueError('Invalid spectator SDP')
    lines = sdp.replace('\r', '').split('\n')
    media = [line for line in lines if line.startswith('m=')]
    if (len(media) != 1 or not media[0].startswith('m=video ')
            or 'a=recvonly' not in lines
            or any(line in ('a=sendrecv', 'a=sendonly', 'a=inactive') or
                   line.startswith('a=sctp') for line in lines)):
        raise ValueError('Spectators receive video only; commands/audio forbidden')


class LatestFrames:
    """Loop-local fanout: one slot per reader; no waiting for slow peers."""
    def __init__(self):
        self._readers = set()
        self.closed = False
        self.drops = 0

    @property
    def metrics(self):
        return {'subscribers': len(self._readers), 'drops': self.drops}

    def subscribe(self):
        if self.closed:
            raise ConnectionError('Source closed')
        q = asyncio.Queue(maxsize=1)
        self._readers.add(q)
        return q

    def unsubscribe(self, q):
        self._readers.discard(q)
        if not q.empty():
            q.get_nowait()
        q.put_nowait(None)

    def publish(self, frame):
        if self.closed:
            return
        for q in self._readers:
            if q.full():
                q.get_nowait()
                self.drops += 1
            q.put_nowait(frame)

    def close(self):
        self.closed = True
        for q in tuple(self._readers):
            self.unsubscribe(q)


class SyntheticSource:
    """Generated pixels only. Never accepts links, files, URLs or callbacks."""
    def frame(self, index):
        import av
        import numpy as np
        pixels = np.zeros((180, 320, 3), dtype=np.uint8)
        pixels[:, (index * 5) % 300: (index * 5) % 300 + 20, 1] = 180
        return av.VideoFrame.from_ndarray(pixels, format='rgb24')

    def allowed(self):
        return True


class ExistingVideoSource:
    """Read the latest decoded frame only; never connects, consumes audio or controls.

    Binds to the existing runtime/link/session/generation. Caller holds no runtime
    lock across await; the permission is checked again at transport send time.
    """
    def __init__(self, runtime, session_id):
        self.runtime, self.session = runtime, session_id
        self.link = runtime.link
        self.generation = runtime.video_generation
        self.epoch = runtime.spectator_screen_gate.epoch
        self.overlay_epoch = runtime.spectator_overlay_gate.epoch
        self._request_watch()

    def _request_watch(self):
        if (getattr(self.link,'raw_remote_play_video',False) is True and
                getattr(getattr(self.runtime,'_target',None),'platform',None)=='PS5'):
            self.runtime._spectator_watch_until = time.monotonic()+3

    def allowed(self):
        r = self.runtime
        self._request_watch()
        return (getattr(self.link,'raw_remote_play_video',False) is True
                and getattr(getattr(r,'_target',None),'platform',None)=='PS5'
                and r.session_id == self.session
                and r.video_generation == self.generation and r.link is self.link
                and r.media_allowed(self.session, self.generation)
                # Owner-authorized policy: strict False disables BOTH OCR gates.
                # Overlay samples also require screen_guard's OCR monitor. Missing,
                # malformed or any other value preserves the protected behavior.
                and (getattr(r, 'spectator_requires_screen_guard', True) is False or (
                    r.cfg.screen_guard_enabled is True
                    and r.spectator_screen_gate.allowed(self.session, self.generation, self.epoch)
                    and r.spectator_overlay_gate.allowed(self.session,self.generation,self.overlay_epoch))))

    def frame(self, index):
        if not self.allowed():
            raise PermissionError('Untrusted spectator screen')
        return self.link.video_frame()


class SpectatorHub:
    """Separate peers and sources; bounded fanout, short lease, CPU kill switch."""
    def __init__(self, *, cap=1, cpu=None, clock=time.monotonic, ice_servers=None):
        if type(cap) is not int or not 1 <= cap <= 50:
            raise ValueError('Invalid spectator cap')
        self.cap, self.cpu, self.clock = cap, cpu, clock
        # Servidores STUN/TURN estáticos já configurados (cfg.ice_servers); nunca dinâmicos.
        self.ice_servers = list(ice_servers or [])
        self.peers, self.sources = {}, {}
        self._lock = asyncio.Lock()

    def _cpu_state(self):
        """(dentro do limite, valor para o log) a partir de uma única leitura."""
        try:
            value = self.cpu() if self.cpu else None
            if type(value) not in (int, float) or not math.isfinite(value):
                return False, 'sem_amostra'
            return 0 <= value <= 70, round(value, 1)
        except Exception:
            return False, 'sem_amostra'

    def healthy(self):
        return self._cpu_state()[0]

    @_private_turn_transport
    async def answer(self, binding, offer, source, allowed, *, lease_seconds=2):
        validate_offer(offer)
        if type(source) is not SyntheticSource and not (REVIEW_APPROVED and type(source) is ExistingVideoSource):
            raise PermissionError('privacy_not_proven: live source blocked')
        cpu_ok, cpu_pct = self._cpu_state()
        if not 0 < lease_seconds <= 2 or not cpu_ok or not allowed() or not source.allowed():
            log.warning('espectador_negado etapa=admissao cpu_ok=%s fonte_ok=%s cpu_pct=%s',
                        cpu_ok, source.allowed(), cpu_pct)
            raise PermissionError('Spectator unavailable')
        if type(source) is ExistingVideoSource and (source.session != binding[1] or source.generation != binding[2]):
            log.warning('espectador_negado etapa=admissao motivo=geracao_divergente')
            raise PermissionError('Spectator generation changed')
        from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
        from aiortc.mediastreams import MediaStreamError
        from .webrtc import guard_track, guard_transport
        from .dtls_compat import ensure_dtls12
        from fractions import Fraction
        ensure_dtls12()  # Espectador pode ser o primeiro peer deste processo.
        # binding = (console, active session, generation, immutable peer id).
        console, session, generation, peer = binding
        async with self._lock:
            if binding in self.peers or sum(k[0] == console for k in self.peers) >= self.cap:
                raise PermissionError('Spectator limit')
            key = (console, session, generation)
            entry = self.sources.get(key)
            if entry is None:
                entry = {'frames': LatestFrames(), 'index': 0}
                self.sources[key] = entry
                async def produce():
                    try:
                        while True:
                            if not self.healthy() or not source.allowed():
                                entry['frames'].close()
                                return
                            frame = source.frame(entry['index'])
                            if frame is not None and source.allowed():
                                entry['frames'].publish(frame)
                            entry['index'] += 1
                            await asyncio.sleep(.1)
                    finally:
                        entry['frames'].close()
                entry['task'] = asyncio.create_task(produce())
            queue = entry['frames'].subscribe()
            pc = RTCPeerConnection(RTCConfiguration(iceServers=[
                RTCIceServer(urls=s.get('urls'), username=s.get('username'), credential=s.get('credential'))
                for s in connection_ice_servers(offer, self.ice_servers) if isinstance(s, dict) and s.get('urls')]))
            lease = PeerLease(clock=self.clock)
            def live():
                return (lease.valid() and allowed() and self.healthy() and source.allowed()
                        and self.peers.get(binding) is record and not entry['frames'].closed)
            def media_live():
                return lease.media_allowed() and live()
            class Track(VideoStreamTrack):
                async def recv(self):
                    while not lease.media_allowed():
                        if not live():
                            raise MediaStreamError
                        await asyncio.sleep(.01)
                    frame = await queue.get()
                    if frame is None or not media_live():
                        raise MediaStreamError
                    # Each encoder gets its own frame/PTS; never mutate player media.
                    copy = frame.reformat(width=320, height=180).to_ndarray(format='rgb24')
                    import av
                    out = av.VideoFrame.from_ndarray(copy, format='rgb24')
                    out.pts, out.time_base = int(time.monotonic() * 90000), Fraction(1, 90000)
                    return out
            track = guard_track(Track(), live)
            record = {'pc': pc, 'track': track, 'source': key, 'queue': queue, 'lease': lease,'answer_ready':False}
            self.peers[binding] = record
            log.info('espectador_peer_criado ativos=%s geracao=%s', len(self.peers), generation)
        @pc.on('datachannel')
        def unexpected(channel):
            channel.close()
            asyncio.create_task(self.close(binding, record))
        @pc.on('track')
        def incoming(track):
            track.stop()
            asyncio.create_task(self.close(binding, record))
        @pc.on('iceconnectionstatechange')
        async def ice_changed():
            log.info('espectador_ice estado=%s coleta=%s locais=%s', pc.iceConnectionState,
                     pc.iceGatheringState, candidate_types(pc.localDescription))
        @pc.on('connectionstatechange')
        async def state_changed():
            log.info('espectador_conexao estado=%s ice=%s', pc.connectionState, pc.iceConnectionState)
            if pc.connectionState in ('failed', 'closed', 'disconnected'):
                await self.close(binding, record)
        async def watch():
            while live():
                await asyncio.sleep(.05)
            await self.close(binding, record)
        record['watch'] = asyncio.create_task(watch())
        try:
            await asyncio.wait_for(pc.setRemoteDescription(RTCSessionDescription(type=offer['type'], sdp=offer['sdp'])), 5)
            sender = pc.addTrack(track)
            send=sender.transport._send_rtp
            async def send_authorized(packet):
                while lease.negotiating and live():
                    await asyncio.sleep(.01)
                if not media_live():
                    raise ConnectionError('Spectator media lease unavailable')
                await send(packet)
            sender.transport._send_rtp=send_authorized
            guard_transport(sender.transport, live)
            answer = await pc.createAnswer()
            await asyncio.wait_for(pc.setLocalDescription(answer), 5)
            if not live():
                raise PermissionError('Spectator revoked during negotiation')
            record['answer_ready']=True
            log.info('espectador_resposta_pronta ativos=%s stun_turn=%s locais=%s remotos=%s', len(self.peers),
                     len(self.ice_servers), candidate_types(pc.localDescription), candidate_types(pc.remoteDescription))
            return {'type': pc.localDescription.type, 'sdp': pc.localDescription.sdp}
        except BaseException:
            await self.close(binding, record)
            raise

    async def close(self, binding, expected=None):
        record = self.peers.get(binding)
        if record is None or (expected is not None and record is not expected):
            return
        self.peers.pop(binding)
        pc = record['pc']
        cpu_ok, cpu_pct = self._cpu_state()
        log.info('espectador_peer_encerrado ativos=%s lease_valida=%s cpu_ok=%s conexao=%s ice=%s cpu_pct=%s',
                 len(self.peers), record['lease'].valid(), cpu_ok,
                 pc.connectionState, pc.iceConnectionState, cpu_pct)
        record['track'].stop()
        entry = self.sources[record['source']]
        entry['frames'].unsubscribe(record['queue'])
        watch = record.get('watch')
        if watch is not None and watch is not asyncio.current_task():
            watch.cancel()
        await record['pc'].close()
        if not any(p['source'] == record['source'] for p in self.peers.values()):
            entry['frames'].close()
            entry['task'].cancel()
            await asyncio.gather(entry['task'], return_exceptions=True)
            if self.sources.get(record['source']) is entry:
                self.sources.pop(record['source'])

    async def stop(self):
        for binding in tuple(self.peers):
            await self.close(binding)

    def renew(self, binding, lease_seconds):
        if not 0 < lease_seconds <= 2:
            raise PermissionError('Invalid spectator lease')
        entry = self.peers.get(binding)
        cpu_ok, cpu_pct = self._cpu_state()
        reason = ('peer_ausente' if entry is None else
                  'negociacao_pendente' if not entry['answer_ready'] else
                  'lease_expirada' if not entry['lease'].valid() else
                  'cpu_indisponivel' if not cpu_ok else None)
        if reason:
            log.warning('espectador_renew_negado motivo=%s cpu_pct=%s', reason, cpu_pct)
            raise PermissionError('Expired spectator peer')
        entry['lease'].renew_ms(round(lease_seconds*1000))
