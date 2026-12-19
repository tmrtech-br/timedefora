"""Diagnóstico ICE limitado a enumerações e números, sem dados de rede."""
import json
import math
import re
import time
from collections import Counter

TYPES = {'host', 'srflx', 'relay', 'prflx', 'mdns'}
STATES = {'new', 'gathering', 'complete', 'checking', 'connected', 'completed', 'disconnected', 'failed', 'closed'}
METRICS = {'currentRoundTripTime', 'availableIncomingBitrate', 'jitterBufferDelay', 'jitterBufferEmittedCount', 'framesDecoded', 'framesDropped', 'totalDecodeTime', 'freezeCount', 'totalFreezesDuration', 'pauseCount', 'totalPausesDuration', 'framesReceived', 'framesPerSecond', 'totalInterFrameDelay', 'totalSquaredInterFrameDelay', 'jitterBufferTargetDelay', 'jitterBufferMinimumDelay', 'keyFramesDecoded', 'qpSum', 'frameWidth', 'frameHeight'}
PAIR_STATES = {'frozen', 'waiting', 'in-progress', 'succeeded', 'failed'}
PAIR_NUMBERS = {'requestsSent', 'responsesReceived', 'bytesSent', 'bytesReceived', 'currentRoundTripTime'}
MAX_PAIRS = 64
MAX_PAYLOAD_BYTES = 4096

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
    if not isinstance(payload, str) or len(payload) > MAX_PAYLOAD_BYTES or not payload.startswith('ice-diag:'):
        return None
    try:
        if len(payload.encode('utf-8')) > MAX_PAYLOAD_BYTES:
            return None
        data = json.loads(payload[9:])
    except (ValueError, TypeError, UnicodeError):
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
    cores = data.get('hardwareConcurrency')
    if type(cores) is int and 1 <= cores <= 1024:
        out['hardwareConcurrency'] = cores
    memory = data.get('deviceMemory')
    if type(memory) in (int, float) and math.isfinite(memory) and 0.25 <= memory <= 8:
        out['deviceMemory'] = memory
    if type(data.get('powerEfficientDecoder')) is bool:
        out['powerEfficientDecoder'] = data['powerEfficientDecoder']
    decoder = data.get('decoderImplementation')
    decoders = ('ExternalDecoder', 'FFmpeg', 'libvpx', 'Dav1d', 'MediaCodec', 'VideoToolbox', 'D3D11', 'GpuVideoDecoder', 'MojoVideoDecoder')
    if isinstance(decoder, str):
        canonical = next((name for name in decoders if name.lower() == decoder.lower()), None)
        if canonical:
            out['decoderImplementation'] = canonical
    if data.get('platform') in ('Android', 'iOS', 'Windows', 'macOS', 'Linux', 'Chrome OS'):
        out['platform'] = data['platform']
    model = data.get('model')
    if (isinstance(model, str) and len(model) <= 32
            and re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]*(?: [A-Za-z0-9][A-Za-z0-9_-]*)?', model)
            and not re.search(r'[A-Za-z0-9]{12}', model)
            and not re.search(r'(?:^| )[A-Fa-f0-9]{8,}(?: |$)', model)):
        out['model'] = model
    for codec in ('avc1.42001f', 'avc1.4d4028'):
        info = data.get(codec)
        if isinstance(info, dict):
            out[codec] = {key: info[key] for key in ('supported', 'smooth', 'powerEfficient') if type(info.get(key)) is bool}
    raw_counts = data.get('candidateCounts')
    if isinstance(raw_counts, dict):
        out['candidateCounts'] = {k: v for k, v in raw_counts.items() if k in TYPES and type(v) is int and 0 <= v <= 10000}
    raw_pairs = data.get('pairs')
    if isinstance(raw_pairs, list):
        pairs = []
        for raw in raw_pairs[:MAX_PAIRS]:
            if not isinstance(raw, dict):
                continue
            pair = {key: raw.get(key) if isinstance(raw.get(key), str) and raw.get(key) in TYPES else 'unknown' for key in ('local', 'remote')}
            value = raw.get('state')
            pair['state'] = value if isinstance(value, str) and value in PAIR_STATES else 'unknown'
            pair['nominated'] = raw.get('nominated') is True
            for key in PAIR_NUMBERS:
                value = raw.get(key)
                if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 1e15:
                    pair[key] = value
            pairs.append(pair)
        out['pairs'] = pairs
        out['pairs_truncated'] = len(raw_pairs) > MAX_PAIRS or data.get('pairs_truncated') is True
    return out

class IceDiagnostic:
    def __init__(self, logger, peer, offer, session):
        self.log, self.peer, self.offer, self.session = logger, peer, offer, session
        self.started = time.monotonic()
        self.times = {}
        self.last_browser = 0.0
        self.previous_browser = None

    def state(self, state):
        try:
            if state in STATES and state not in self.times:
                self.times[state] = round((time.monotonic() - self.started) * 1000)
            self.emit(state)
        except Exception:
            pass  # Diagnóstico nunca interfere no estado ICE nem registra exceções privadas.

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
        if state in ('complete', 'connected', 'completed', 'failed'):
            self.checklist(state)

    def checklist(self, state):
        try:
            conn = self.peer.sctp.transport.transport._connection
            items = []
            checklist = list(getattr(conn, '_check_list', ()))
            for pair in checklist[:MAX_PAIRS]:
                def kind(candidate):
                    value = getattr(candidate, 'type', None)
                    return value if isinstance(value, str) and value in TYPES else 'unknown'
                pair_state = getattr(getattr(pair, 'state', None), 'name', '').lower().replace('_', '-')
                stats = getattr(pair, 'stats', None)
                def number(key):
                    value = getattr(stats, key, None)
                    return value if type(value) is int and 0 <= value <= 10**15 else None
                items.append({'local': kind(getattr(pair, 'local_candidate', None)),
                              'remoto': kind(getattr(pair, 'remote_candidate', None)),
                              'estado': pair_state if pair_state in PAIR_STATES else 'unknown',
                              'nominado': getattr(pair, 'nominated', False) is True,
                              'requests_sent': number('requests_sent'), 'responses_received': number('responses_received')})
            names = set()
            sdp = self.offer.get('sdp', '') if isinstance(self.offer, dict) else ''
            if isinstance(sdp, str):
                for line in sdp.splitlines():
                    fields = line.split()
                    if line.startswith('a=candidate:') and len(fields) >= 8 and fields[6:8] == ['typ', 'host'] and fields[4].lower().endswith('.local'):
                        names.add(fields[4].lower())
            accepted = {getattr(c, 'host', '').lower() for c in getattr(conn, '_remote_candidates', ())
                        if isinstance(getattr(c, 'host', None), str) and getattr(c, 'host', '').lower().endswith('.local')}
            resolved = len(names & accepted)
            pending = getattr(conn, '_remote_candidates_resolving', None)
            pending = pending if type(pending) is int and pending >= 0 else None
            self.log.info('event=ice.checklist sessao=%s estado=%s pares=%s truncado=%s mdns=%s', self.session, state, items, len(checklist) > MAX_PAIRS,
                          {'anunciados': len(names), 'resolvidos': resolved, 'nao_admitidos': len(names) - resolved,
                           'pendentes': pending, 'motivo_nao_admitido': 'indisponivel'})
        except Exception:
            self.log.info('event=ice.checklist sessao=%s estado=%s disponivel=false', self.session, state)

    def browser(self, payload):
        data = safe_browser(payload)
        now = time.monotonic()
        if data is None or now - self.last_browser < 9:
            return
        self.last_browser = now
        self.log.info('event=ice.diagnostico sessao=%s navegador=%s', self.session, data)
        previous = self.previous_browser
        self.previous_browser = (now, data)
        if previous:
            elapsed = now - previous[0]
            old = previous[1]
            def delta(key):
                a, b = data.get(key), old.get(key)
                return a - b if a is not None and b is not None and a >= b else None
            freezes, delay, frames = delta('totalFreezesDuration'), delta('totalInterFrameDelay'), delta('framesDecoded')
            freeze_rate = round(freezes * 60000 / elapsed, 2) if freezes is not None and elapsed > 0 else None
            frame_delay = round(delay * 1000 / frames, 2) if delay is not None and frames else None
            self.log.info('event=ice.diagnostico sessao=%s freeze_ms_por_min=%s atraso_medio_quadro_ms=%s', self.session, freeze_rate, frame_delay)
