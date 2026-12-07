import { CONTROL_SAMPLE_MS, ControlState, type ConsoleCommand } from './input-state';
export type { ConsoleCommand } from './input-state';
const channels = new Map<string, { channel: RTCDataChannel; state: ControlState; flush: (sampleMouse?: boolean) => boolean }>();

export function resetWebRtcControls(sessionId: string): void {
  const entry = channels.get(sessionId);
  if (entry) { entry.state.reset(performance.now()); entry.flush(); }
}

export function registerWebRtcControls(sessionId: string, channel: RTCDataChannel, fastMouse = false): () => void {
  const state = new ControlState(performance.now());
  let congested = false;
  const resetLocal = () => {
    state.reset(performance.now());
    window.dispatchEvent(new Event('locaplay-input-reset'));
  };
  const flush = (sampleMouse = false, mouseOnly = false) => {
    if (channel.readyState !== 'open') return false;
    if (channel.bufferedAmount > 1024) {
      if (!congested) { congested = true; resetLocal(); }
      return false;
    }
    try { channel.send(state.packet(performance.now(), sampleMouse, mouseOnly)); congested = false; return true; }
    catch { resetLocal(); return false; }
  };
  channels.set(sessionId, { channel, state, flush });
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
  // Eixos são consolidados no próximo tick; bordas de botão saem imediatamente.
  if (command.type === 'button') return entry.flush();
  return true;
}

export function hasWebRtcControl(sessionId: string): boolean {
  const channel = channels.get(sessionId)?.channel;
  return !!channel && channel.readyState === 'open' && channel.bufferedAmount <= 1024;
}

export function addWebRtcMouse(sessionId: string, dx: number, dy: number, sensitivity: number): boolean {
  const entry = channels.get(sessionId);
  if (!entry || !hasWebRtcControl(sessionId)) return false;
  entry.state.addMouse(dx, dy, sensitivity);
  return true;
}
