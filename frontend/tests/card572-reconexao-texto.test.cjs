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
const NOT_YOUR_NET_RE = /não na sua internet/i;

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
  const winListeners = new Map();
  const nav = online === undefined ? { userAgent: 'Test' } : { userAgent: 'Test', onLine: online };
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
  const win = {
    location: { search: '' },
    addEventListener: (name, fn) => {
      const set = winListeners.get(name) ?? new Set();
      set.add(fn);
      winListeners.set(name, set);
    },
    removeEventListener: (name, fn) => {
      winListeners.get(name)?.delete(fn);
    },
  };
  const connText = load('lib/consoleConnectionText.ts');
  const diag = load('lib/ice-diagnostics.ts', clock);
  const Component = load('components/ConsoleVideo.tsx', {
    AbortController,
    RTCPeerConnection: Peer,
    MediaStream: class {},
    URLSearchParams,
    window: win,
    navigator: nav,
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
    tree: () => tree,
    text: () => JSON.stringify(tree, (k, v) => (k === 'ref' ? undefined : v)),
    setOnline: async (value) => {
      nav.onLine = value;
      if (value) {
        for (const fn of winListeners.get('online') || []) fn();
      }
      await flush();
    },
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

function collectNodes(node, out = []) {
  if (!node || typeof node !== 'object') return out;
  if (Array.isArray(node)) {
    for (const item of node) collectNodes(item, out);
    return out;
  }
  out.push(node);
  if (node.props?.children) collectNodes(node.props.children, out);
  return out;
}

test('card 572 (A1/M1): inferVideoFailureOrigin prioriza offline explícito e não afirma serviço sem resposta do servidor', () => {
  const { inferVideoFailureOrigin } = load('lib/consoleConnectionText.ts');
  assert.equal(typeof inferVideoFailureOrigin, 'function');
  // A1: offline explícito do jogador vence mesmo em player_connecting (consoleReconnecting: true) ou timeout_sinalizacao.
  assert.equal(inferVideoFailureOrigin({ cause: 'conexao_falhou', consoleReconnecting: true, online: false }), 'player_network');
  assert.equal(inferVideoFailureOrigin({ cause: 'timeout_primeiro_quadro', consoleReconnecting: true, online: false }), 'player_network');
  assert.equal(inferVideoFailureOrigin({ cause: 'timeout_sinalizacao', consoleReconnecting: true, online: false }), 'player_network');
  assert.equal(inferVideoFailureOrigin({ cause: 'timeout_sinalizacao', online: false }), 'player_network');
  assert.equal(inferVideoFailureOrigin({ cause: 'erro_sinalizacao', online: false }), 'player_network');

  // A1: mesmo online durante player_connecting, queda WebRTC ou falta de imagem é unknown (não prova falha do serviço).
  assert.equal(inferVideoFailureOrigin({ cause: 'conexao_falhou', consoleReconnecting: true, online: true }), 'unknown');
  assert.equal(inferVideoFailureOrigin({ cause: 'timeout_primeiro_quadro', consoleReconnecting: true, online: true }), 'unknown');

  // M1: timeout_sinalizacao online também é unknown (pode ser rota/Wi-Fi travado sem saída).
  assert.equal(inferVideoFailureOrigin({ cause: 'timeout_sinalizacao', online: true }), 'unknown');

  // Apenas resposta explícita do serviço (5xx / códigos conhecidos) classifica como service quando online.
  assert.equal(inferVideoFailureOrigin({ cause: 'erro_sinalizacao', httpStatus: 503, errorCode: 'video_unavailable', online: true }), 'service');
  assert.equal(inferVideoFailureOrigin({ cause: 'erro_sinalizacao', httpStatus: 500, online: true }), 'service');
  assert.equal(inferVideoFailureOrigin({ cause: 'timeout_primeiro_quadro', online: true }), 'unknown');
  assert.equal(inferVideoFailureOrigin({ cause: 'conexao_falhou', online: true }), 'unknown');
});

test('card 572 (A1/M1): texto após 8 tentativas nunca diz "não na sua internet" e não culpa Wi-Fi/VPN sem sinal offline', () => {
  const { videoRetryExhaustedText } = load('lib/consoleConnectionText.ts');
  assert.equal(typeof videoRetryExhaustedText, 'function');

  for (const cause of ['erro_sinalizacao', 'timeout_sinalizacao', 'timeout_primeiro_quadro', 'conexao_falhou', 'controle_caiu']) {
    const serviceMsg = videoRetryExhaustedText({ cause, origin: 'service', maxAttempts: 8 });
    assert.match(serviceMsg, /8 tentativas/i);
    assert.match(serviceMsg, /serviço do console/i);
    assert.match(serviceMsg, /Tentar de novo/i);
    assert.match(serviceMsg, /Suporte/i);
    assert.doesNotMatch(serviceMsg, PLAYER_NETWORK_RE, `service/${cause} não deve culpar Wi-Fi/VPN`);
    assert.doesNotMatch(serviceMsg, NOT_YOUR_NET_RE, `service/${cause} não deve afirmar "não na sua internet"`);
    assert.doesNotMatch(serviceMsg, JARGON_RE, `service/${cause} não deve usar jargão técnico`);

    const unknownMsg = videoRetryExhaustedText({ cause, origin: 'unknown', maxAttempts: 8 });
    assert.match(unknownMsg, /8 tentativas/i);
    assert.match(unknownMsg, /Tentar de novo/i);
    assert.match(unknownMsg, /Suporte/i);
    assert.doesNotMatch(unknownMsg, PLAYER_NETWORK_RE, `unknown/${cause} não deve culpar Wi-Fi/VPN`);
    assert.doesNotMatch(unknownMsg, NOT_YOUR_NET_RE, `unknown/${cause} não deve afirmar "não na sua internet"`);
    assert.doesNotMatch(unknownMsg, JARGON_RE, `unknown/${cause} não deve usar jargão técnico`);
  }

  const playerMsg = videoRetryExhaustedText({ cause: 'conexao_falhou', origin: 'player_network', maxAttempts: 8 });
  assert.match(playerMsg, /8 tentativas/i);
  assert.match(playerMsg, /Wi-Fi/);
  assert.match(playerMsg, /VPN/);
  assert.doesNotMatch(playerMsg, NOT_YOUR_NET_RE);
  assert.doesNotMatch(playerMsg, JARGON_RE);
});

test('card 572: reconnectSecondsLeft trata prazo válido, vencido, ausente e inválido (NaN)', () => {
  const { reconnectSecondsLeft } = load('lib/consoleConnectionText.ts');
  assert.equal(typeof reconnectSecondsLeft, 'function');
  const base = Date.parse('2026-12-27T12:00:00.000Z');
  assert.equal(reconnectSecondsLeft('2026-12-27T12:00:24.200Z', base), 25);
  assert.equal(reconnectSecondsLeft('2026-12-27T12:00:00.500Z', base), 1);
  assert.equal(reconnectSecondsLeft('2026-12-27T11:59:55.000Z', base), 0);
  assert.equal(reconnectSecondsLeft(null, base), null);
  assert.equal(reconnectSecondsLeft(undefined, base), null);
  assert.equal(reconnectSecondsLeft('invalido', base), null);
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

test('card 572 (A1): ConsoleVideo offline durante player_connecting (reconnecting=true) orienta rede do jogador e nunca diz "não na sua internet"', async (t) => {
  const m = mountConsoleVideo({
    fetchReject: true,
    online: false,
    initialProps: { reconnecting: true, reconnectSeconds: 30, awaitingVideo: true },
  });
  t.after(m.cleanup);
  await m.ready;
  assert.match(m.text(), /sem conexão com a internet/i);
  assert.doesNotMatch(m.text(), /serviço do console está instável/i);
  for (let i = 0; i < 7; i++) {
    await m.tick(6000);
  }
  const text = m.text();
  assert.match(text, /8 tentativas/);
  assert.match(text, /Wi-Fi/);
  assert.match(text, /VPN/);
  assert.doesNotMatch(text, NOT_YOUR_NET_RE);
  assert.doesNotMatch(text, /serviço do console/i);
});

test('card 572 (M1): ConsoleVideo em timeout de sinalização (35 s) com navegador offline orienta internet e online fica neutro', async (t) => {
  const offline = mountConsoleVideo({ holdAnswer: true, online: false, initialProps: { reconnecting: true, reconnectSeconds: 40 } });
  t.after(offline.cleanup);
  await offline.ready;
  for (let i = 0; i < 8; i++) {
    await offline.tick(35000);
    if (i < 7) await offline.tick(6000);
  }
  assert.match(offline.text(), /Wi-Fi/);
  assert.match(offline.text(), /VPN/);
  assert.doesNotMatch(offline.text(), NOT_YOUR_NET_RE);

  const online = mountConsoleVideo({ holdAnswer: true, online: true });
  t.after(online.cleanup);
  await online.ready;
  for (let i = 0; i < 8; i++) {
    await online.tick(35000);
    if (i < 7) await online.tick(6000);
  }
  assert.match(online.text(), /8 tentativas/);
  assert.doesNotMatch(online.text(), PLAYER_NETWORK_RE);
  assert.doesNotMatch(online.text(), NOT_YOUR_NET_RE);
  assert.doesNotMatch(online.text(), JARGON_RE);
});

test('card 572 (B2): quando a internet volta (evento online), overlay para de exibir "Sem conexão com a internet" imediatamente', async (t) => {
  const m = mountConsoleVideo({ fetchReject: true, online: false });
  t.after(m.cleanup);
  await m.ready;
  assert.match(m.text(), /Sem conexão com a internet/);
  await m.setOnline(true);
  assert.doesNotMatch(m.text(), /Sem conexão com a internet/);
  assert.match(m.text(), /Reconectando ao console/);
});

test('card 572 (B1): overlay não duplica role="status" com o banner de reconexão nem envolve contagem regressiva em role="status"', async (t) => {
  const withBanner = mountConsoleVideo({
    status: 503,
    errorCode: 'video_unavailable',
    online: true,
    initialProps: { reconnecting: true, hadVideo: true, reconnectSeconds: 24 },
  });
  t.after(withBanner.cleanup);
  await withBanner.ready;
  const overlayNodes = collectNodes(withBanner.tree()).filter((n) => n.props?.className === 'cv-overlay');
  assert.equal(overlayNodes.length, 1);
  const statusInBannerMode = collectNodes(overlayNodes[0]).filter((n) => n.props?.role === 'status');
  assert.equal(statusInBannerMode.length, 0, 'durante banner de reconexão ativo, overlay não duplica role="status"');

  // Quando falha em definitivo (8 tentativas), role="status" volta para anunciar o erro.
  for (let i = 0; i < 7; i++) await withBanner.tick(6000);
  const failedOverlay = collectNodes(withBanner.tree()).find((n) => n.props?.className === 'cv-overlay');
  assert.equal(failedOverlay.props?.role, 'status');

  // Página de jogo coloca role="status" só no título do banner, sem repetir a contagem por segundo.
  const page = fs.readFileSync(path.join(__dirname, '../src/app/jogar/[sessionId]/page.tsx'), 'utf8');
  assert.match(page, /<b role="status">\{banner\.title\}<\/b>/);
  assert.match(page, /reconnectSecondsLeft\(s\.console_connection\?\.deadline, now\(\)\)/);
});

test('card 572: ConsoleVideo em falha 503 do serviço esgota 8 tentativas sem culpar Wi-Fi/VPN e sem "não na sua internet"', async (t) => {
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
  assert.doesNotMatch(text, NOT_YOUR_NET_RE);
  assert.doesNotMatch(text, JARGON_RE);
});

test('card 572: ConsoleVideo em queda WebRTC sem sinal de rede do jogador não culpa Wi-Fi/VPN nem diz rede bloqueada', async (t) => {
  const m = mountConsoleVideo({ online: true, initialProps: { reconnecting: true, reconnectSeconds: 20 } });
  t.after(m.cleanup);
  await m.ready;
  for (let i = 0; i < 8; i++) {
    await m.failConnection();
    if (i < 7) await m.tick(6000);
  }
  const text = m.text();
  assert.match(text, /8 tentativas/);
  assert.doesNotMatch(text, PLAYER_NETWORK_RE);
  assert.doesNotMatch(text, NOT_YOUR_NET_RE);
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
