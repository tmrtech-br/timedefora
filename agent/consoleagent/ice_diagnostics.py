"""Diagnóstico ICE limitado a enumerações e números, sem dados de rede."""
import json
import math
import time
from collections import Counter

TYPES = {'host', 'srflx', 'relay', 'prflx', 'mdns'}
STATES = {'new', 'gathering', 'complete', 'checking', 'connected', 'completed', 'disconnected', 'failed', 'closed'}
METRICS = {'currentRoundTripTime', 'availableIncomingBitrate', 'jitterBufferDelay', 'jitterBufferEmittedCount', 'framesDecoded', 'framesDropped', 'totalDecodeTime', 'freezeCount'}

def candidates(sdp):
    result = Counter()
    if not isinstance(sdp, str):
        return {}
    for line in (sdp or '').splitlines():
        fields = line.split()
        if not line.startswith('a=candidate:') or len(fields) < 8 or fields[6] != 'typ':
            continue
        kind = fields[7] if fields[7] in TYPES else 'unknown'
        if kind == 'host' and fields[4].lower().endswith('.local'):
            kind = 'mdns'
        result[kind] += 1
    return dict(sorted(result.items()))

def safe_browser(payload):
    if not isinstance(payload, str) or len(payload) > 2048 or not payload.startswith('ice-diag:'):
        return None
    try:
        data = json.loads(payload[9:])
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    out = {}
    for key in ('local', 'remote'):
        value = data.get(key)
        out[key] = value if isinstance(value, str) and value in TYPES else 'unknown'
    for key in METRICS:
        value = data.get(key)
        if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1e15:
            out[key] = value
    return out

class IceDiagnostic:
    def __init__(self, logger, peer, offer, session):
        self.log, self.peer, self.offer, self.session = logger, peer, offer, session
        self.started = time.monotonic()
        self.times = {}
        self.last_browser = 0.0

    def state(self, state):
        if state in STATES and state not in self.times:
            self.times[state] = round((time.monotonic() - self.started) * 1000)
        self.emit(state)

    def emit(self, state):
        local_sdp = getattr(getattr(self.peer, 'localDescription', None), 'sdp', '')
        remote_sdp = self.offer.get('sdp', '') if isinstance(self.offer, dict) else ''
        pair = None
        try:
            ice = self.peer.sctp.transport.transport
            pair = ice._connection._nominated.get(1)
        except (AttributeError, KeyError, TypeError):
            pass
        def kind(c):
            value = getattr(c, 'type', None)
            return value if value in TYPES else 'unknown'
        local = kind(getattr(pair, 'local_candidate', None))
        remote = kind(getattr(pair, 'remote_candidate', None))
        protocol = getattr(getattr(pair, 'local_candidate', None), 'transport', '')
        protocol = protocol.lower() if isinstance(protocol, str) else ''
        if protocol not in ('udp', 'tcp'): protocol = 'unknown'
        state = state if state in STATES else 'unknown'
        self.log.info('event=ice.diagnostico sessao=%s local=%s remoto=%s par=%s/%s protocolo=%s tempos_ms=%s estado=%s motivo=%s',
            self.session, candidates(local_sdp), candidates(remote_sdp), local, remote, protocol,
            self.times, state, 'ice_failed' if state == 'failed' else 'indisponivel')

    def browser(self, payload):
        data = safe_browser(payload)
        now = time.monotonic()
        if data is None or now - self.last_browser < 9:
            return
        self.last_browser = now
        self.log.info('event=ice.diagnostico sessao=%s navegador=%s', self.session, data)
