const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const source = fs.readFileSync(path.join(__dirname, '../src/components/ConsoleVideo.tsx'), 'utf8');
const compiled = ts.transpileModule(source, { compilerOptions: {
  module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
} }).outputText;

async function mount({ legacy = false, paused = false } = {}) {
  const effects = [], calls = [], frames = new Map();
  let refs = 0, peer, reloads = 0;
  const video = { play: async () => {}, srcObject: null,
    requestVideoFrameCallback: legacy ? undefined : (fn) => { frames.set(1, fn); return 1; },
    cancelVideoFrameCallback: (id) => frames.delete(id),
  };
  class Peer {
    constructor() { peer = this; this.iceGatheringState = 'complete'; }
    createDataChannel() { return { addEventListener() {}, readyState: 'open' }; }
    addTransceiver() {}
    async createOffer() { return { type: 'offer', sdp: 'offer' }; }
    async setLocalDescription(offer) { this.localDescription = offer; }
    async setRemoteDescription() {}
    close() {}
  }
  const exports = {};
  vm.runInNewContext(compiled, {
    exports, AbortController, performance, RTCPeerConnection: Peer, MediaStream: class {},
    setTimeout, clearTimeout, setInterval, clearInterval,
    fetch: async (url, init) => {
      calls.push({ url, init });
      return { ok: true, json: async () => url.endsWith('/webrtc')
        ? { answer: { type: 'answer', sdp: 'answer' } } : {} };
    },
    require(name) {
      if (name === 'react') return {
        useCallback: (fn) => fn,
        useEffect: (fn) => effects.push(fn),
        useRef: (value) => ({ current: refs++ === 0 ? video : value }),
        useState: (value) => [value, () => {}],
      };
      if (name === 'react/jsx-runtime') return { jsx: () => null, jsxs: () => null };
      if (name === '@/lib/consoleConnectionText') return { videoOverlayText: () => ({ title: 'Aguarde', body: 'Recuperando' }) };
      if (name === '@/lib/api') return { csrfToken: () => 'csrf' };
      if (name === '@/lib/reconnect-diagnostics') return { recordReconnectEvent() {} };
      if (name === '@/lib/webrtc-controls') return { registerWebRtcControls: () => () => {} };
      if (name === '@/lib/tuning') return { currentTuning: () => ({}), applyJitterTarget() {} };
      return {};
    },
  });
  exports.default({ sessionId: 'session', token: 'input-token', muted: true, paused,
    awaitingVideo: true, videoGeneration: 7, onVideoReady: () => reloads++, onToggleSound() {} });
  const cleanups = effects.map((fn) => fn()).filter(Boolean);
  await new Promise(setImmediate);
  return { calls, frames, video, peer, reloads: () => reloads,
    cleanup: () => cleanups.forEach((fn) => fn()) };
}

test('ICE e trilha não confirmam imagem; quadro renderizado confirma geração com token', async (t) => {
  const m = await mount();
  t.after(m.cleanup);
  m.peer.connectionState = 'connected';
  m.peer.onconnectionstatechange();
  m.peer.ontrack({ track: { kind: 'video' }, receiver: {} });
  assert.equal(m.calls.filter((c) => c.url.endsWith('/video-ready')).length, 0);
  m.frames.get(1)();
  await new Promise(setImmediate);
  const acks = m.calls.filter((c) => c.url.endsWith('/video-ready'));
  assert.equal(acks.length, 1);
  assert.equal(acks[0].init.headers['X-Input-Token'], 'input-token');
  assert.equal(acks[0].init.headers['X-CSRF-Token'], 'csrf');
  assert.deepEqual(JSON.parse(acks[0].init.body), { video_generation: 7 });
  assert.equal(m.reloads(), 1);
});

test('navegador antigo negocia vídeo e deixa o servidor aplicar o teto', async (t) => {
  const m = await mount({ legacy: true });
  t.after(m.cleanup);
  m.peer.ontrack({ track: { kind: 'video' }, receiver: {} });
  assert.ok(m.calls.some((c) => c.url.endsWith('/webrtc')));
  assert.equal(m.calls.filter((c) => c.url.endsWith('/video-ready')).length, 0);
});

test('quadro atrasado de um peer desmontado não confirma outra conexão', async () => {
  const m = await mount();
  m.peer.ontrack({ track: { kind: 'video' }, receiver: {} });
  const stale = m.frames.get(1);
  m.cleanup();
  stale();
  await new Promise(setImmediate);
  assert.equal(m.calls.filter((c) => c.url.endsWith('/video-ready')).length, 0);
});

test('durante queda do agente o vídeo continua pausado', async (t) => {
  const m = await mount({ paused: true });
  t.after(m.cleanup);
  assert.equal(m.calls.length, 0);
  assert.equal(m.peer, undefined);
});

test('navegador sem callback de quadro confirma só quando o vídeo tem dimensões', async (t) => {
  const m = await mount({ legacy: true });
  t.after(m.cleanup);
  const listeners = {};
  m.video.addEventListener = (name, fn) => { listeners[name] = fn; };
  m.video.videoWidth = 0;
  m.peer.ontrack({ track: { kind: 'video' }, receiver: {} });
  listeners.loadeddata();
  await new Promise(setImmediate);
  assert.equal(m.calls.filter((c) => c.url.endsWith('/video-ready')).length, 0);
  m.video.videoWidth = 1280;
  listeners.resize();
  await new Promise(setImmediate);
  assert.equal(m.calls.filter((c) => c.url.endsWith('/video-ready')).length, 1);
});


test('P9 oculta pixels retidos no render de pausa e de outra geracao', () => {
  function render({ paused = false, videoGeneration = 7, token = 'input-token' } = {}) {
    const exports = {};
    vm.runInNewContext(compiled, {
      exports,
      require(name) {
        if (name === 'react') return {
          useEffect() {}, useCallback: (fn) => fn, useRef: (value) => ({ current: value }),
          useState: (value) => [value === 'connecting' ? 'live'
            : value === null ? JSON.stringify(['session', 'input-token', 7, 0]) : value, () => {}],
        };
        if (name === 'react/jsx-runtime') return { jsx: (type, props) => ({ type, props }), jsxs: (type, props) => ({ type, props }) };
        if (name === '@/lib/consoleConnectionText') return { videoOverlayText: () => ({ title: 'Aguarde', body: 'Recuperando' }) };
        return {};
      },
    });
    return exports.default({ sessionId: 'session', token, paused, videoGeneration, muted: true, onToggleSound() {} });
  }
  const video = (tree) => tree.props.children.find((node) => node?.type === 'video');
  assert.equal(video(render()).props.style.visibility, 'visible');
  for (const props of [{ paused: true }, { videoGeneration: 8 }, { token: 'new-token' }]) {
    const tree = render(props);
    assert.equal(video(tree).props.style.visibility, 'hidden');
    assert.ok(tree.props.children.some((node) => node?.props?.className === 'cv-overlay'));
  }
  const css = fs.readFileSync(path.join(__dirname, '../src/app/globals.css'), 'utf8');
  assert.match(css, /\.cv-overlay \{[^}]*background: rgb\(5, 4, 9\);/);
});
