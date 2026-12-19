// Build a new summary from an allowlist. Never serialize reports, IDs or errors:
// candidate records can contain addresses, credentials and browser-specific fields.
const candidateTypes = ['host', 'srflx', 'relay', 'prflx'] as const;
function allowed(value: unknown, values: readonly string[]): string {
  return typeof value === 'string' && values.includes(value) ? value : 'indisponível';
}
function count(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;
}

export type TurnUsage = { via_relay: boolean; bytes: number };

/** Monta somente campos numéricos e tipos públicos; nunca encaminha o relatório bruto. */
export function summarizeBrowserIce(report: RTCStatsReport): Record<string, unknown> {
  let selected: string | undefined, fallback: RTCStats | undefined, video: RTCStats | undefined;
  const candidateCounts: Record<string, number> = {};
  const pairs: Record<string, unknown>[] = [];
  report.forEach(item => {
    if (item.type === 'transport' && typeof item.selectedCandidatePairId === 'string') selected = item.selectedCandidatePairId;
    if (item.type === 'candidate-pair' && item.state === 'succeeded' && item.nominated) fallback = item;
    if (item.type === 'inbound-rtp' && (item.kind === 'video' || item.mediaType === 'video')) video = item;
    if (item.type === 'local-candidate') {
      const type = item.candidateType === 'host' && typeof item.address === 'string' && item.address.toLowerCase().endsWith('.local')
        ? 'mdns' : allowed(item.candidateType, candidateTypes);
      candidateCounts[type] = (candidateCounts[type] ?? 0) + 1;
    }
    if (item.type === 'candidate-pair') {
      const summary: Record<string, unknown> = {
        local: allowed(report.get(item.localCandidateId)?.candidateType, candidateTypes),
        remote: allowed(report.get(item.remoteCandidateId)?.candidateType, candidateTypes),
        state: allowed(item.state, ['frozen', 'waiting', 'in-progress', 'succeeded', 'failed']),
        nominated: item.nominated === true,
      };
      for (const key of ['requestsSent', 'responsesReceived', 'bytesSent', 'bytesReceived', 'currentRoundTripTime']) {
        const value: unknown = item[key];
        if (typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1e15) summary[key] = value;
      }
      pairs.push(summary);
    }
  });
  const pair = selected ? report.get(selected) : fallback;
  const result: Record<string, unknown> = {
    local: allowed(pair && report.get(pair.localCandidateId)?.candidateType, candidateTypes),
    remote: allowed(pair && report.get(pair.remoteCandidateId)?.candidateType, candidateTypes),
    candidateCounts, pairs: pairs.slice(0, 64), pairs_truncated: pairs.length > 64,
  };
  for (const [item, keys] of [[pair, ['currentRoundTripTime', 'availableIncomingBitrate']],
    [video, ['jitterBufferDelay', 'jitterBufferEmittedCount', 'framesDecoded', 'framesDropped', 'totalDecodeTime', 'freezeCount', 'totalFreezesDuration', 'pauseCount', 'totalPausesDuration', 'framesReceived', 'framesPerSecond', 'totalInterFrameDelay', 'totalSquaredInterFrameDelay', 'jitterBufferTargetDelay', 'jitterBufferMinimumDelay', 'keyFramesDecoded', 'qpSum', 'frameWidth', 'frameHeight']]] as const) {
    for (const key of keys) {
      const value: unknown = item?.[key];
      if (typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1e15) result[key] = value;
    }
  }
  const videoFields = video as (RTCStats & { powerEfficientDecoder?: unknown; decoderImplementation?: unknown }) | undefined;
  if (typeof videoFields?.powerEfficientDecoder === 'boolean') result.powerEfficientDecoder = videoFields.powerEfficientDecoder;
  // Decoder implementation is browser-provided; accept only known implementation labels.
  if (typeof videoFields?.decoderImplementation === 'string' && /^(ExternalDecoder|FFmpeg|libvpx|Dav1d|MediaCodec|VideoToolbox|D3D11|GpuVideoDecoder|MojoVideoDecoder)$/i.test(videoFields.decoderImplementation)) result.decoderImplementation = videoFields.decoderImplementation;
  return result;
}


/** Informações opt-in limitadas; rejeições e APIs ausentes não interrompem a sessão. */
export async function collectDecoderCapabilities(nav: Navigator): Promise<Record<string, unknown>> {
  const result: Record<string, unknown> = {};
  const n = nav as Navigator & { deviceMemory?: number; userAgentData?: { platform?: string; getHighEntropyValues?: (hints: string[]) => Promise<{ model?: string }> } };
  if (Number.isInteger(n.hardwareConcurrency) && n.hardwareConcurrency >= 1 && n.hardwareConcurrency <= 1024) result.hardwareConcurrency = n.hardwareConcurrency;
  if (typeof n.deviceMemory === 'number' && Number.isFinite(n.deviceMemory) && n.deviceMemory >= 0.25 && n.deviceMemory <= 8) result.deviceMemory = n.deviceMemory;
  const ua = n.userAgentData;
  if (ua && ['Android', 'iOS', 'Windows', 'macOS', 'Linux', 'Chrome OS'].includes(ua.platform ?? '')) result.platform = ua.platform;
  if (ua?.getHighEntropyValues) {
    try {
      const { model } = await ua.getHighEntropyValues(['model']);
      if (typeof model === 'string' && model.length <= 32 && !/[\r\n]/.test(model) && /^[A-Za-z][A-Za-z0-9_-]*(?: [A-Za-z0-9][A-Za-z0-9_-]*)?$/.test(model) && !/[A-Za-z0-9]{12}/.test(model) && !/(?:^| )[a-f0-9]{8,}(?: |$)/i.test(model)) result.model = model;
    } catch { /* indisponível */ }
  }
  if (nav.mediaCapabilities?.decodingInfo) {
    for (const codec of ['avc1.42001f', 'avc1.4d4028']) {
      try {
        const info = await nav.mediaCapabilities.decodingInfo({ type: 'file', video: { contentType: `video/mp4; codecs="${codec}"`, width: 1280, height: 720, bitrate: 4500000, framerate: 60 } });
        result[codec] = { supported: info.supported === true, smooth: info.smooth === true, powerEfficient: info.powerEfficient === true };
      } catch { /* indisponível */ }
    }
  }
  return result;
}

/** Limita bytes no canal de controle, inclusive o prefixo e texto UTF-8. */
export function serializeBrowserIce(report: RTCStatsReport, device: Record<string, unknown> = {}): string | null {
  const summary = { ...summarizeBrowserIce(report), ...device };
  const pairs = summary.pairs as Record<string, unknown>[];
  const encoder = new TextEncoder();
  let payload = 'ice-diag:' + JSON.stringify(summary);
  while (encoder.encode(payload).byteLength > 4096 && pairs.length) {
    pairs.pop();
    summary.pairs_truncated = true;
    payload = 'ice-diag:' + JSON.stringify(summary);
  }
  return encoder.encode(payload).byteLength <= 4096 ? payload : null;
}

export function summarizeTurnUsage(report: RTCStatsReport | null): TurnUsage | null {
  if (!report) return null;
  let selected: string | undefined, fallback: RTCStats | undefined;
  let bytes = 0;
  report.forEach(item => {
    if (item.type === 'transport' && typeof item.selectedCandidatePairId === 'string') selected = item.selectedCandidatePairId;
    if (item.type === 'candidate-pair' && item.state === 'succeeded' && item.nominated) fallback = item;
    if (item.type === 'inbound-rtp' && (item.kind === 'video' || item.mediaType === 'video')) bytes += count(item.bytesReceived) ?? 0;
  });
  const pair = (selected ? report.get(selected) : fallback) as RTCIceCandidatePairStats | undefined;
  if (!pair || !Number.isSafeInteger(bytes)) return null;
  return { via_relay: report.get(pair.localCandidateId)?.candidateType === 'relay'
    || report.get(pair.remoteCandidateId)?.candidateType === 'relay', bytes };
}

export async function collectTurnUsage(conn: RTCPeerConnection): Promise<TurnUsage | null> {
  if (typeof conn.getStats !== 'function') return null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([
      conn.getStats().then(summarizeTurnUsage, () => null),
      new Promise<null>(resolve => { timer = setTimeout(() => resolve(null), 1500); }),
    ]);
  } catch { return null; }
  finally { clearTimeout(timer); }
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
