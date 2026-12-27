// Card 572: Reconexão — texto claro, sem sugerir Wi-Fi/VPN quando o problema é do serviço ou sem sinal explícito do jogador.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load(file, globals = {}) {
  const exports = {};
  const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
  vm.runInNewContext(
    ts.transpileModule(source, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2020,
        jsx: ts.JsxEmit.ReactJSX,
      },
    }).outputText,
    { exports, TextEncoder, ...globals },
  );
  return exports;
}

const JARGON_RE = /\b(ICE|SDP|WebRTC|DTLS|TURN|STUN|HTTP|503|sinaliza[cç][aã]o|primeiro quadro)\b/i;
const PLAYER_NETWORK_RE = /Wi-Fi|VPN|economia de dados|rede bloqueada/i;

function mountConsoleVideo({
  status = 200,
  errorCode,
  fetchReject = false,
  online,
  holdAnswer = false,
  initialProps = {},
} = {}) {
  const hooks = [];
  const peers = [];
  const timers = new Map();
  let index = 0;
  let pending = [];
  let dirty = false;
  let tree;
  let nextTimer = 0;
  const element = {
    play: async () => {},
    srcObject: null,
    readyState: 0,
    videoWidth: 0,
    videoHeight: 0,
    requestVideoFrameCallback: () => 1,
    cancelVideoFrameCallback: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  const react = {
    useRef(value) {
      const i = index++;
      return (hooks[i] ??= { current: i === 0 ? element : value });
    },
    useState(value) {
      const i = index++;
      hooks[i] ??= { value };
      return [
        hooks[i].value,
        (v) => {
          hooks[i].value = typeof v === 'function' ? v(hooks[i].value) : v;
          dirty = true;
        },
      ];
    },
    useCallback(fn, deps) {
      const i = index++;
      const prev = hooks[i];
      if (!prev || deps.some((d, j) => d !== prev.deps[j])) hooks[i] = { deps, fn };
      return hooks[i].fn;
    },
    useEffect(fn, deps) {
      const i = index++;
      const prev = hooks[i];
      if (!prev || deps.some((d, j) => d !== prev.deps[j])) {
        pending.push(() => {
          prev?.cleanup?.();
          hooks[i] = { deps, cleanup: fn() };
        });
      }
    },
  };
  class Peer {
    constructor() {
      peers.push(this);
      this.iceGatheringState = 'complete';
      this.iceConnectionState = 'checking';
      this.connectionState = 'new';
    }
    createDataChannel() {
      return { readyState: 'open', bufferedAmount: 0, addEventListener() {}, send() {} };
    }
    addTransceiver() {}
    async createOffer() { return { type: 'offer', sdp: 'offer' }; }
    async setLocalDescription(offer) { this.localDescription = offer; }
    async setRemoteDescription() {}
    async getStats() { return new Map(); }
    close() { this.closed = true; }
  }
  const clock = {
    setTimeout: (fn, ms) => {
      timers.set(++nextTimer, { fn, ms });
      return nextTimer;
    },
    clearTimeout: (id) => timers.delete(id),
    setInterval: () => 0,
    clearInterval: () => {},
  };
  const connText = load('lib/consoleConnectionText.ts');
  const diag = load('lib/ice-diagnostics.ts', clock);
  const Component = load('components/ConsoleVideo.tsx', {
    AbortController,
    RTCPeerConnection: Peer,
    MediaStream: class {},
    URLSearchParams,
    navigator: online === undefined ? { userAgent: 'Test' } : { userAgent: 'Test', onLine: online },
    ...clock,
    console: { debug() {} },
    Date,
    performance: { now: () => 0 },
    fetch: async (url) => {
      if (fetchReject) throw new TypeError('Failed to fetch');
      if (holdAnswer && String(url).endsWith('/webrtc')) return new Promise(() => {});
      if (String(url).endsWith('/webrtc') && status !== 200) {
        return { ok: false, status, json: async () => ({ code: errorCode || 'video_unavailable', detail: 'indisponível' }) };
      }
      return { ok: true, status: 200, json: async () => ({ answer: { type: 'answer', sdp: 'answer' } }) };
    },
    require: (name) =>
      ({
        react,
        'react/jsx-runtime': { jsx: (type, props) => ({ type, props }), jsxs: (type, props) => ({ type, props }) },
        '@/lib/ice-diagnostics': diag,
        '@/lib/api': { csrfToken: () => '' },
        '@/lib/reconnect-diagnostics': { recordReconnectEvent() {} },
        '@/lib/consoleConnectionText': connText,
        '@/lib/webrtc-controls': { registerWebRtcControls: () => () => {} },
        '@/lib/tuning': { currentTuning: () => ({}), applyJitterTarget() {} },
      }[name] || {}),
  }).default;

  const props = { sessionId: 's572', token: 'tok', muted: true, hadVideo: true, onToggleSound() {}, ...initialProps };
  async function flush() {
    for (let n = 0; n < 8; n++) {
      if (dirty) {
        dirty = false;
        index = 0;
        tree = Component(props);
        const effects = pending;
        pending = [];
        effects.forEach((fn) => fn());
      }
      await new Promise(setImmediate);
    }
  }
  dirty = true;
  return {
    peers,
    ready: flush(),
    text: () => JSON.stringify(tree, (k, v) => (k === 'ref' ? undefined : v)),
    tick: async (ms) => {
      const entries = [...timers];
      for (const [id, timer] of entries) {
        if (timer.ms === ms && timers.delete(id)) timer.fn();
      }
      await flush();
    },
    failConnection: async () => {
      const peer = peers.at(-1);
      peer.connectionState = 'failed';
      peer.onconnectionstatechange();
      await flush();
    },
    cleanup: () => hooks.forEach((h) => h?.cleanup?.()),
  };
}

test('card 572: inferVideoFailureOrigin separa serviço, rede do jogador (offline explícito) e origem indeterminada', () => {
  const { inferVideoFailureOrigin } = load('lib/consoleConnectionText.ts');
  assert.equal(typeof inferVideoFailureOrigin, 'function');
  assert.equal(inferVideoFailureOrigin({ cause: 'erro_sinalizacao', httpStatus: 503, errorCode: 'video_unavailable', online: true }), 'service');
  assert.equal(inferVideoFailureOrigin({ cause: 'timeout_sinalizacao', online: true }), 'service');
  assert.equal(inferVideoFailureOrigin({ cause: 'timeout_primeiro_quadro', consoleReconnecting: true, online: true }), 'service');
  assert.equal(inferVideoFailureOrigin({ cause: 'timeout_primeiro_quadro', online: true }), 'unknown');
  assert.equal(inferVideoFailureOrigin({ cause: 'conexao_falhou', online: true }), 'unknown');
  assert.equal(inferVideoFailureOrigin({ cause: 'conexao_falhou', online: false }), 'player_network');
  assert.equal(inferVideoFailureOrigin({ cause: 'erro_sinalizacao', online: false }), 'player_network');
  // Erro explícito do servidor 5xx nunca culpa a rede do jogador mesmo se online oscilar.
  assert.equal(inferVideoFailureOrigin({ cause: 'erro_sinalizacao', httpStatus: 503, errorCode: 'video_unavailable', online: false }), 'service');
});

test('card 572: texto após 8 tentativas não culpa Wi-Fi/VPN em falha do serviço ou sem sinal da rede do jogador', () => {
  const { videoRetryExhaustedText } = load('lib/consoleConnectionText.ts');
  assert.equal(typeof videoRetryExhaustedText, 'function');

  for (const cause of ['erro_sinalizacao', 'timeout_sinalizacao', 'timeout_primeiro_quadro', 'conexao_falhou', 'controle_caiu']) {
    const serviceMsg = videoRetryExhaustedText({ cause, origin: 'service', maxAttempts: 8 });
    assert.match(serviceMsg, /8 tentativas/i);
    assert.match(serviceMsg, /serviço do console/i);
    assert.match(serviceMsg, /Tentar de novo/i);
    assert.match(serviceMsg, /Suporte/i);
    assert.doesNotMatch(serviceMsg, PLAYER_NETWORK_RE, `service/${cause} não deve culpar Wi-Fi/VPN`);
    assert.doesNotMatch(serviceMsg, JARGON_RE, `service/${cause} não deve usar jargão técnico`);

    const unknownMsg = videoRetryExhaustedText({ cause, origin: 'unknown', maxAttempts: 8 });
    assert.match(unknownMsg, /8 tentativas/i);
    assert.match(unknownMsg, /Tentar de novo/i);
    assert.match(unknownMsg, /Suporte/i);
    assert.doesNotMatch(unknownMsg, PLAYER_NETWORK_RE, `unknown/${cause} não deve culpar Wi-Fi/VPN`);
    assert.doesNotMatch(unknownMsg, JARGON_RE, `unknown/${cause} não deve usar jargão técnico`);
  }

  const playerMsg = videoRetryExhaustedText({ cause: 'conexao_falhou', origin: 'player_network', maxAttempts: 8 });
  assert.match(playerMsg, /8 tentativas/i);
  assert.match(playerMsg, /Wi-Fi/);
  assert.match(playerMsg, /VPN/);
  assert.doesNotMatch(playerMsg, JARGON_RE);
});

test('card 572: faixa e overlay exibem tempo restante quando há dado e omitem contagem quando não há (nunca 0 segundos)', () => {
  const { connectionBannerText, videoOverlayText } = load('lib/consoleConnectionText.ts');

  const bannerOne = connectionBannerText({ hadVideo: true, reopeningGame: false, reconnectSeconds: 1 });
  assert.match(bannerOne.body, /por mais 1 segundo\b/);
  assert.doesNotMatch(bannerOne.body, /1 segundos/);
  assert.doesNotMatch(bannerOne.body, PLAYER_NETWORK_RE);

  const bannerNoTime = connectionBannerText({ hadVideo: true, reopeningGame: false, reconnectSeconds: null });
  assert.equal(bannerNoTime.title, 'Reconectando ao console');
  assert.doesNotMatch(bannerNoTime.body, /0 segundos|por mais \d/);
  assert.doesNotMatch(bannerNoTime.body, PLAYER_NETWORK_RE);

  const bannerZero = connectionBannerText({ hadVideo: true, reopeningGame: true, reconnectSeconds: 0 });
  assert.equal(bannerZero.title, 'Reabrindo o jogo contratado');
  assert.doesNotMatch(bannerZero.body, /0 segundos|por mais \d/);

  const pausedNoTime = videoOverlayText({ mode: 'paused', hadVideo: true, reconnecting: true, reconnectSeconds: null });
  assert.equal(pausedNoTime.title, 'Reconectando ao console');
  assert.doesNotMatch(pausedNoTime.body, /0 segundos|outra aba/);

  const pausedOne = videoOverlayText({ mode: 'paused', hadVideo: true, reconnecting: true, reconnectSeconds: 1 });
  assert.match(pausedOne.body, /por mais 1 segundo\b/);

  const retryingWithTime = videoOverlayText({ mode: 'retrying', hadVideo: true, reconnectSeconds: 24, attempt: 2, maxAttempts: 8, origin: 'service' });
  assert.match(retryingWithTime.body, /24 segundos/);
  assert.match(retryingWithTime.body, /tentativa 2 de 8/);
  assert.doesNotMatch(retryingWithTime.body, PLAYER_NETWORK_RE);

  const retryingOffline = videoOverlayText({ mode: 'retrying', hadVideo: true, attempt: 2, maxAttempts: 8, origin: 'player_network' });
  assert.match(`${retryingOffline.title} ${retryingOffline.body}`, /sem internet|sem conexão com a internet/i);
  assert.match(retryingOffline.body, /Wi-Fi|dados móveis/i);
  assert.match(retryingOffline.body, /tentativa 2 de 8/);
});

test('card 572: ConsoleVideo em falha 503 do serviço esgota 8 tentativas sem culpar Wi-Fi/VPN', async (t) => {
  const m = mountConsoleVideo({ status: 503, errorCode: 'video_unavailable', online: true });
  t.after(m.cleanup);
  await m.ready;
  for (let i = 0; i < 7; i++) {
    assert.match(m.text(), /tentativa \d de 8/);
    assert.doesNotMatch(m.text(), PLAYER_NETWORK_RE);
    await m.tick(6000);
  }
  const text = m.text();
  assert.match(text, /Não foi possível mostrar a imagem agora/);
  assert.match(text, /8 tentativas/);
  assert.match(text, /serviço do console/i);
  assert.doesNotMatch(text, PLAYER_NETWORK_RE);
  assert.doesNotMatch(text, JARGON_RE);
});

test('card 572: ConsoleVideo em queda WebRTC sem sinal de rede do jogador não culpa Wi-Fi/VPN nem diz rede bloqueada', async (t) => {
  const m = mountConsoleVideo({ online: true });
  t.after(m.cleanup);
  await m.ready;
  for (let i = 0; i < 8; i++) {
    await m.failConnection();
    if (i < 7) await m.tick(6000);
  }
  const text = m.text();
  assert.match(text, /8 tentativas/);
  assert.doesNotMatch(text, PLAYER_NETWORK_RE);
  assert.doesNotMatch(text, JARGON_RE);
});

test('card 572: ConsoleVideo com navegador offline (sinal explícito do jogador) orienta rede do jogador', async (t) => {
  const m = mountConsoleVideo({ fetchReject: true, online: false });
  t.after(m.cleanup);
  await m.ready;
  assert.match(m.text(), /sem internet|sem conexão com a internet/i);
  assert.match(m.text(), /tentativa 1 de 8/);
  for (let i = 0; i < 7; i++) {
    await m.tick(6000);
  }
  const text = m.text();
  assert.match(text, /8 tentativas/);
  assert.match(text, /Wi-Fi/);
  assert.match(text, /VPN/);
  assert.doesNotMatch(text, JARGON_RE);
});

test('card 572: ConsoleVideo mostra tempo restante durante retrying quando reconnectSeconds é informado', async (t) => {
  const m = mountConsoleVideo({ status: 503, errorCode: 'video_unavailable', online: true, initialProps: { reconnecting: true, reconnectSeconds: 24 } });
  t.after(m.cleanup);
  await m.ready;
  const text = m.text();
  assert.match(text, /24 segundos/);
  assert.match(text, /tentativa 1 de 8/);
  assert.doesNotMatch(text, PLAYER_NETWORK_RE);
});

test('card 572: página de jogo preserva ausência de prazo (null) e informa estado reconnecting ao ConsoleVideo', () => {
  const page = fs.readFileSync(path.join(__dirname, '../src/app/jogar/[sessionId]/page.tsx'), 'utf8');
  assert.match(page, /const reconnectLeft = s\.console_connection\?\.deadline \? Math\.max\(0, Math\.ceil\(\(Date\.parse\(s\.console_connection\.deadline\) - now\(\)\) \/ 1000\)\) : null;/);
  assert.match(page, /reconnecting=\{reconnecting\}/);
});
