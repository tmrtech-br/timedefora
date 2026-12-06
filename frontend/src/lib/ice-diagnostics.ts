// Build a new summary from an allowlist. Never serialize reports, IDs or errors:
// candidate records can contain addresses, credentials and browser-specific fields.
const candidateTypes = ['host', 'srflx', 'relay', 'prflx'] as const;
function allowed(value: unknown, values: readonly string[]): string {
  return typeof value === 'string' && values.includes(value) ? value : 'indisponível';
}
function count(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;
}

// Bound collection while the peer is still open. Abort only cancels collection;
// neither rejected errors nor late reports are published.
export function collectIceDiagnostic(conn: RTCPeerConnection | null, signal: AbortSignal): string | Promise<string> {
  const iceState = conn?.iceConnectionState;
  if (!conn || typeof conn.getStats !== 'function' || signal.aborted) return summarizeIceDiagnostic(null, iceState);
  return new Promise<RTCStatsReport | null>(resolve => {
    let settled = false;
    const finish = (value: RTCStatsReport | null) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal.removeEventListener('abort', cancel);
      resolve(value);
    };
    const cancel = () => finish(null);
    const timer = setTimeout(cancel, 1500);
    signal.addEventListener('abort', cancel, { once: true });
    try { void conn.getStats().then(finish, cancel); }
    catch { cancel(); }
  }).then(report => summarizeIceDiagnostic(report, iceState));
}

export function summarizeIceDiagnostic(report: RTCStatsReport | null, iceState: unknown): string {
  const local = new Set<string>(), remote = new Set<string>();
  let selected: string | undefined;
  let fallback: RTCStats | undefined;
  let dtls = 'indisponível';
  let bytes: number | null = null, packets: number | null = null, frames: number | null = null;
  report?.forEach(item => {
    if (item.type === 'local-candidate') local.add(allowed(item.candidateType, candidateTypes));
    if (item.type === 'remote-candidate') remote.add(allowed(item.candidateType, candidateTypes));
    if (item.type === 'transport') {
      if (typeof item.selectedCandidatePairId === 'string') selected = item.selectedCandidatePairId;
      dtls = allowed(item.dtlsState, ['new', 'connecting', 'connected', 'closed', 'failed']);
    }
    if (item.type === 'candidate-pair' && item.state === 'succeeded' && item.nominated === true) fallback = item;
    if (item.type === 'inbound-rtp' && (item.kind === 'video' || item.mediaType === 'video')) {
      const add = (prev: number | null, value: unknown) => {
        const next = count(value);
        return next === null ? prev : count((prev ?? 0) + next);
      };
      bytes = add(bytes, item.bytesReceived);
      packets = add(packets, item.packetsReceived);
      frames = add(frames, item.framesDecoded);
    }
  });
  const pair = (selected ? report?.get(selected) : fallback) as RTCIceCandidatePairStats | undefined;
  const localCandidate = pair && report?.get(pair.localCandidateId);
  const remoteCandidate = pair && report?.get(pair.remoteCandidateId);
  const types = (values: Set<string>) => [...values].sort().join(',') || 'indisponível';
  const protocol = allowed(localCandidate?.protocol, ['udp', 'tcp']);
  return `ICE ${allowed(iceState, ['new', 'checking', 'connected', 'completed', 'disconnected', 'failed', 'closed'])}; `
    + `DTLS ${dtls}; candidatos local ${types(local)}, remoto ${types(remote)}; `
    + `par ${allowed(localCandidate?.candidateType, candidateTypes)}/${allowed(remoteCandidate?.candidateType, candidateTypes)} ${protocol}; `
    + `RTP vídeo: ${bytes ?? 'indisponível'} bytes, ${packets ?? 'indisponível'} pacotes, ${frames ?? 'indisponível'} quadros decodificados`;
}
