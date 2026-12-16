/** Receive-only peer lifecycle. Credentials live only in this instance. */
export type ViewerStatus = 'idle' | 'connecting' | 'watching' | 'stopped' | 'error';
type Request = <T>(path: string, init: { method: string; json?: unknown; headers?: Record<string, string>; signal?: AbortSignal }) => Promise<T>;
type Options = {
  request: Request;
  peer?: () => RTCPeerConnection;
  onStream: (stream: MediaStream | null) => void;
  onStatus: (status: ViewerStatus, message?: string) => void;
};

export class SpectatorSession {
  private pc: RTCPeerConnection | null = null;
  private abort: AbortController | null = null;
  private token: string | null = null;
  private generation = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private leaseTimer: ReturnType<typeof setTimeout> | null = null;
  private stream: MediaStream | null = null;
  private closing = false;
  private attempt: string | null = null;
  constructor(private reservation: string, private options: Options) {}

  stop(status: ViewerStatus = 'stopped', message?: string) {
    this.generation++;
    const owned = this.pc !== null || this.token !== null || this.abort !== null;
    const attempt = this.attempt; this.attempt = null;
    this.abort?.abort(); this.abort = null;
    if (this.timer) clearTimeout(this.timer);
    if (this.leaseTimer) clearTimeout(this.leaseTimer);
    this.timer = null;
    this.leaseTimer = null;
    this.token = null;
    const pc = this.pc; this.pc = null;
    if (pc) {
      pc.ontrack = null; pc.onconnectionstatechange = null; pc.oniceconnectionstatechange = null;
      pc.getReceivers().forEach((receiver) => receiver.track?.stop());
      pc.close();
    }
    this.stream?.getTracks().forEach((track) => track.stop());
    this.stream = null;
    this.options.onStream(null);
    this.options.onStatus(status, message);
    if (owned) {
      this.closing = true;
      // Local video is already closed, even if server cleanup cannot be reached.
      void this.options.request(`/reservations/${this.reservation}/spectator-close`, { method: 'POST', json: { attempt_id: attempt } })
        .catch(() => {}).finally(() => { this.closing = false; });
    }
  }

  async start() {
    // Explicit retry only; never start while a previous close can revoke a new grant.
    if (this.pc || this.abort || this.closing) return;
    const generation = ++this.generation;
    const attempt = crypto.randomUUID(); this.attempt = attempt;
    const abort = new AbortController(); this.abort = abort;
    const current = () => this.generation === generation && !abort.signal.aborted;
    this.options.onStatus('connecting');
    try {
      const grant = await this.options.request<{token: string; ice_servers?: RTCIceServer[]; turn_ticket?: string}>(`/reservations/${this.reservation}/spectator-token`,
        { method: 'POST', json: { attempt_id: attempt }, signal: abort.signal });
      if (!current()) return;
      this.token = grant.token;
      const pc = this.options.peer?.() ?? new RTCPeerConnection({ iceServers: Array.isArray(grant.ice_servers) ? grant.ice_servers : [] });
      this.pc = pc;
      pc.addTransceiver('video', { direction: 'recvonly' });
      pc.ontrack = (event) => {
        if (!current() || event.track.kind !== 'video') { event.track.stop(); return; }
        const stream = event.streams[0] ?? new MediaStream([event.track]);
        this.stream = stream;
        this.options.onStream(stream); this.options.onStatus('watching');
      };
      pc.oniceconnectionstatechange = () => {
        if (current()) console.info('[espectador] ice', pc.iceConnectionState, 'coleta', pc.iceGatheringState);
      };
      pc.onconnectionstatechange = () => {
        if (current() && pc.connectionState === 'connected') {
          // Only candidate types; never addresses, SDP, tickets or credentials.
          void pc.getStats?.().then((stats) => {
            if (!current()) return;
            stats.forEach((pair) => {
              if (pair.type !== 'candidate-pair' || pair.state !== 'succeeded' || !pair.nominated) return;
              const local = stats.get(pair.localCandidateId);
              const remote = stats.get(pair.remoteCandidateId);
              console.info('espectador_relay', { relay: local?.candidateType === 'relay' || remote?.candidateType === 'relay' });
            });
          }).catch(() => {});
        }
        if (current()) console.info('[espectador] conexao', pc.connectionState, 'ice', pc.iceConnectionState);
        if (current() && ['failed', 'closed', 'disconnected'].includes(pc.connectionState))
          this.stop('error', 'A transmissão foi interrompida.');
      };
      await pc.setLocalDescription(await pc.createOffer());
      if (!current()) return;
      if (pc.iceGatheringState !== 'complete') {
        await new Promise<void>((resolve, reject) => {
          const cleanup = () => {
            clearTimeout(timeout); pc.removeEventListener('icegatheringstatechange', changed);
            abort.signal.removeEventListener('abort', cancelled);
          };
          const changed = () => { if (pc.iceGatheringState === 'complete') { cleanup(); resolve(); } };
          const cancelled = () => { cleanup(); reject(new Error('cancelled')); };
          const timeout = setTimeout(() => { cleanup(); reject(new Error('ICE timeout')); }, 5000);
          pc.addEventListener('icegatheringstatechange', changed);
          abort.signal.addEventListener('abort', cancelled, { once: true });
          changed();
        });
      }
      if (!current() || !pc.localDescription) return;
      const answer = await this.options.request<{answer: RTCSessionDescriptionInit}>(
        `/reservations/${this.reservation}/spectator-offer`, { method: 'POST',
          json: { type: 'offer', sdp: pc.localDescription.sdp, ...(grant.turn_ticket ? { turn_ticket: grant.turn_ticket } : {}) },
          headers: { 'X-Spectator-Token': this.token }, signal: abort.signal });
      if (!current()) return;
      await pc.setRemoteDescription(answer.answer);
      if (!current()) return;
      const armLease = () => {
        if (this.leaseTimer) clearTimeout(this.leaseTimer);
        this.leaseTimer = setTimeout(() => {
          if (current()) this.stop('error', 'A autorização para assistir foi interrompida.');
        }, 1800);
      };
      armLease();
      const renew = async () => {
        if (!current() || !this.token) return;
        const started = performance.now();
        try {
          await this.options.request(`/reservations/${this.reservation}/spectator-renew`, {
            method: 'POST', json: {}, headers: { 'X-Spectator-Token': this.token }, signal: abort.signal });
          if (current()) {
            armLease();
            // Keep start-to-start cadence; DB/network time already spent must
            // not be added to the short media lease. Requests remain serialized.
            this.timer = setTimeout(() => { void renew(); }, Math.max(0, 700 - (performance.now() - started)));
          }
        } catch {
          if (current()) this.stop('error', 'A autorização para assistir foi encerrada.');
        }
      };
      // Negotiation can take longer than a short agent lease; immediately revalidate.
      void renew();
    } catch {
      if (current()) this.stop('error', 'Não foi possível iniciar a transmissão.');
    }
  }
}
