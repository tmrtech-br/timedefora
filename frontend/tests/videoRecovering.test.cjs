// Card 470: agente aguardando reinício não gasta as 8 tentativas nem sugere Wi-Fi/VPN.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load(file, context) {
  const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
  const exports = {};
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
  } }).outputText, { exports, ...context });
  return exports;
}

async function run(code, rounds = 12) {
  const effects = [], states = [], retries = [], modes = [];
  let refs = 0;
  const video = { play: async () => {}, srcObject: null };
  class Peer {
    constructor() { this.iceGatheringState = 'complete'; }
    createDataChannel() { return { addEventListener() {} }; }
    addTransceiver() {}
    async createOffer() { return { type: 'offer', sdp: 'offer' }; }
    async setLocalDescription(offer) { this.localDescription = offer; }
    close() {}
  }
  const component = load('components/ConsoleVideo.tsx', {
    AbortController, performance, RTCPeerConnection: Peer, MediaStream: class {}, console: { debug() {} },
    setTimeout: (fn, ms) => { if (ms < 20000) retries.push({ fn, ms }); return retries.length; },
    clearTimeout() {}, setInterval: () => 0, clearInterval() {},
    fetch: async (url) => url.endsWith('/webrtc')
      ? { ok: false, status: 503, json: async () => ({ code, detail: 'indisponível' }) }
      : { ok: true, json: async () => ({}) },
    require(name) {
      if (name === 'react') return {
        useCallback: (fn) => fn,
        useEffect: (fn) => effects.push(fn),
        useRef: (value) => ({ current: refs++ === 0 ? video : value }),
        useState: (value) => [value, (next) => states.push(next)],
      };
      if (name === 'react/jsx-runtime') return { jsx: () => null, jsxs: () => null };
      if (name === '@/lib/consoleConnectionText') {
        const real = load('lib/consoleConnectionText.ts', {});
        return { ...real, videoOverlayText: (o) => { modes.push(o.mode); return real.videoOverlayText(o); } };
      }
      if (name === '@/lib/api') return { csrfToken: () => 'csrf' };
      if (name === '@/lib/reconnect-diagnostics') return { recordReconnectEvent() {} };
      if (name === '@/lib/webrtc-controls') return { registerWebRtcControls: () => () => {} };
      if (name === '@/lib/tuning') return { currentTuning: () => ({}) };
      if (name === '@/lib/ice-diagnostics') return { collectIceDiagnostic: () => '', collectTurnUsage: async () => null };
      return {};
    },
  });
  component.default({ sessionId: 'session', token: 't', muted: true, paused: false,
    awaitingVideo: false, videoGeneration: 1, onToggleSound() {} });
  const videoEffect = effects.find((fn) => String(fn).includes('RTCPeerConnection'));
  const waits = [];
  for (let i = 0; i < rounds; i++) {
    const cleanup = videoEffect();
    for (let n = 0; n < 5; n++) await new Promise(setImmediate);
    const retry = retries.shift();
    cleanup?.();
    if (!retry) break;
    waits.push(retry.ms);
  }
  return { states, waits };
}

test('reinício pendente continua tentando sem falhar nem culpar a rede', async () => {
  const { states, waits } = await run('agent_restart_pending');
  assert.equal(waits.length, 12);
  assert.ok(waits.every((ms) => ms >= 6000));
  assert.ok(!states.includes('failed'));
  assert.ok(!states.some((s) => typeof s === 'string' && /Wi-Fi|VPN/.test(s)));
});

test('outras falhas continuam limitadas a 8 tentativas', async () => {
  const { states, waits } = await run('video_unavailable');
  assert.equal(waits.length, 7);
  assert.ok(states.includes('failed'));
});

test('texto de recuperação não fala em rede', () => {
  const { videoOverlayText } = load('lib/consoleConnectionText.ts', {});
  const text = videoOverlayText({ mode: 'recovering', hadVideo: true });
  assert.match(`${text.title} ${text.body}`, /recuperando/);
  assert.doesNotMatch(`${text.title} ${text.body}`, /Wi-Fi|VPN|tentativa \d/);
});
