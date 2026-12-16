import { CONTROL_SAMPLE_MS, ControlState, type ConsoleCommand } from './input-state';
export type { ConsoleCommand } from './input-state';
/** MEL-0132: com ?eixorapido=1, uma mudança de eixo sai logo (respeitando este intervalo mínimo entre envios), sem esperar o próximo tick de 32 ms. */
export const AXIS_MIN_GAP_MS = 8;
const channels = new Map<string, { channel: RTCDataChannel; state: ControlState; flush: (sampleMouse?: boolean) => boolean; axisChanged: () => void }>();

export function resetWebRtcControls(sessionId: string): void {
  const entry = channels.get(sessionId);
  if (entry) { entry.state.reset(performance.now()); entry.flush(); }
}

export function registerWebRtcControls(sessionId: string, channel: RTCDataChannel, fastMouse = false, fastAxes = false, robustControls = false): () => void {
  const state = new ControlState(performance.now(), robustControls);
  let congested = false;
  let lastSent = -Infinity;
  let axisTimer: ReturnType<typeof setTimeout> | null = null;
  const resetLocal = (congestion = false) => {
    state.reset(performance.now());
    window.dispatchEvent(Object.assign(new Event('locaplay-input-reset'), { detail: { congestion: robustControls && congestion } }));
  };
  const flush = (sampleMouse = false, mouseOnly = false) => {
    if (channel.readyState !== 'open') return false;
    if (channel.bufferedAmount > 1024) {
      if (!congested) { congested = true; resetLocal(true); }
      return false;
    }
    try {
      channel.send(state.packet(performance.now(), sampleMouse, mouseOnly));
      const recovered = congested;
      congested = false; lastSent = performance.now();
      if (robustControls && recovered) window.dispatchEvent(new Event('locaplay-input-recovered'));
      return true;
    }
    catch { resetLocal(); return false; }
  };
  const axisChanged = () => {
    if (!fastAxes || axisTimer !== null) return;
    const wait = AXIS_MIN_GAP_MS - (performance.now() - lastSent);
    if (wait <= 0) { flush(); return; }
    axisTimer = setTimeout(() => { axisTimer = null; flush(); }, wait);
  };
  channels.set(sessionId, { channel, state, flush, axisChanged });
  const opened = () => { resetLocal(); flush(); };
  const closed = () => resetLocal();
  channel.addEventListener('open', opened);
  channel.addEventListener('close', closed);
  channel.addEventListener('error', closed);
  let intermediate = false;
  const timer = setInterval(() => {
    intermediate = fastMouse && !intermediate;
    if (!intermediate) flush(true); // mantém heartbeat e outros eixos em 32 ms
    else if (state.hasMouse()) flush(true, true);
  }, fastMouse ? CONTROL_SAMPLE_MS / 2 : CONTROL_SAMPLE_MS);
  if (channel.readyState === 'open') opened();
  return () => {
    state.reset(performance.now()); flush();
    clearInterval(timer);
    if (axisTimer !== null) { clearTimeout(axisTimer); axisTimer = null; }
    channel.removeEventListener('open', opened);
    channel.removeEventListener('close', closed);
    channel.removeEventListener('error', closed);
    if (channels.get(sessionId)?.channel === channel) { channels.delete(sessionId); resetLocal(); }
  };
}

export function sendWebRtcControl(sessionId: string, command: ConsoleCommand): boolean {
  const entry = channels.get(sessionId);
  if (!entry || !hasWebRtcControl(sessionId)) return false;
  entry.state.update(command);
  // Eixos são consolidados no próximo tick (ou logo, com eixorapido); bordas de botão saem imediatamente.
  if (command.type === 'button') return entry.flush();
  entry.axisChanged();
  return true;
}

export function hasWebRtcControl(sessionId: string): boolean {
  const channel = channels.get(sessionId)?.channel;
  return !!channel && channel.readyState === 'open' && channel.bufferedAmount <= 1024;
}

export function addWebRtcMouse(sessionId: string, dx: number, dy: number, sensitivity: number): boolean {
  const entry = channels.get(sessionId);
  if (!entry || !hasWebRtcControl(sessionId)) return false;
  entry.state.addMouse(dx, dy, sensitivity, performance.now());
  return true;
}
