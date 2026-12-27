const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load(file, globals = {}) {
  const exports = {};
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX },
  }).outputText, { exports, TextEncoder, ...globals });
  return exports;
}
const sensitive = '192.0.2.5 2001:db8::1 candidate:1 ufrag secret Bearer token v=0\r\na=ice-pwd:secret';
const report = () => new Map([
  ['local', { type: 'local-candidate', candidateType: 'srflx', protocol: 'udp', address: sensitive, port: 1234 }],
  ['remote', { type: 'remote-candidate', candidateType: 'host', protocol: 'udp', address: sensitive }],
  ['pair', { type: 'candidate-pair', localCandidateId: 'local', remoteCandidateId: 'remote', state: 'succeeded', nominated: true }],
  ['transport', { type: 'transport', selectedCandidatePairId: 'pair', dtlsState: 'connected' }],
  ['rtp', { type: 'inbound-rtp', kind: 'video', bytesReceived: 1024, packetsReceived: 12, framesDecoded: 0, sdp: sensitive }],
]);
test('reconexão não mostra diagnóstico técnico ao jogador', async t => {
  const m = await mount({ stats: () => report() }); t.after(m.cleanup);
  await m.tick(20000);
  assert.match(m.text(), /Reconectando ao console/);
  assert.doesNotMatch(m.text(), /ICE|DTLS|candidatos local|RTP video/);
  assert.match(JSON.stringify(m.logs), /candidatos local srflx/);
});
test('diagnóstico ICE usa apenas valores permitidos, inclusive com campos adulterados', () => {
  const { summarizeIceDiagnostic } = load('lib/ice-diagnostics.ts');
  const output = summarizeIceDiagnostic(report(), 'checking');
  assert.match(output, /srflx.*host.*udp/);
  assert.match(output, /1024/);
  assert.match(output, /12/);
  assert.match(output, /connected/);
  const bad = report();
  for (const row of bad.values()) for (const key of Object.keys(row)) {
    if (!['type', 'localCandidateId', 'remoteCandidateId', 'selectedCandidatePairId', 'kind'].includes(key)) row[key] = sensitive;
  }
  for (const summary of [output, summarizeIceDiagnostic(bad, sensitive), summarizeIceDiagnostic(null, sensitive)]) {
    assert.doesNotMatch(summary, /\b(?:\d{1,3}\.){3}\d{1,3}\b|[a-f\d]+:[a-f\d]*:|candidate:|ufrag|Bearer|v=0|ice-pwd|secret|token/i);
  }
});

test('coleta trata ausência de getStats e exceção síncrona sem expor erro', async () => {
  const timers = new Map();
  const { collectIceDiagnostic, summarizeIceDiagnostic } = load('lib/ice-diagnostics.ts', {
    setTimeout: fn => { timers.set(1, fn); return 1; }, clearTimeout: id => timers.delete(id),
  });
  const signal = new AbortController().signal;
  const expected = summarizeIceDiagnostic(null, 'checking');
  assert.equal(collectIceDiagnostic({ iceConnectionState: 'checking' }, signal), expected);
  assert.equal(await collectIceDiagnostic({ iceConnectionState: 'checking', getStats() { throw Error(sensitive); } }, signal), expected);
  assert.equal(timers.size, 0);
});

async function mount({ legacy = false, statsReject = false, stats, status = 200, holdAnswer = false, turn = false, usageFailures = 0, search, userAgent = '', rejectCapabilities = false } = {}) {
  let releaseAnswer; const answerGate = new Promise(resolve => { releaseAnswer = resolve; });
  const hooks = [], peers = [], timers = new Map(), logs = [], frames = new Map();
  const events = new Map();
  const calls = [], intervals = new Map();
  let time = 0;
  let index, pending = [], dirty = false, tree, nextTimer = 0;
  const element = { play: async () => {}, srcObject: null, readyState: 0, videoWidth: 0, videoHeight: 0,
    requestVideoFrameCallback: legacy ? undefined : fn => { frames.set(1, fn); return 1; },
    cancelVideoFrameCallback: id => frames.delete(id),
    addEventListener: (name, fn) => events.set(name, fn),
    removeEventListener: name => events.delete(name),
  };
  const react = {
    useRef(value) { const i = index++; return hooks[i] ??= { current: i === 0 ? element : value }; },
    useState(value) { const i = index++; hooks[i] ??= { value }; return [hooks[i].value, v => {
      hooks[i].value = typeof v === 'function' ? v(hooks[i].value) : v; dirty = true;
    }]; },
    useCallback(fn) { index++; return fn; },
    useEffect(fn, deps) { const i = index++; const prev = hooks[i];
      if (!prev || deps.some((d, j) => d !== prev.deps[j])) pending.push(() => {
        prev?.cleanup?.(); hooks[i] = { deps, cleanup: fn() };
      });
    },
  };
  class Peer {
    constructor() { peers.push(this); this.iceGatheringState = 'complete'; this.iceConnectionState = 'checking'; }
    createDataChannel() { const listeners = {}; this.sent = []; this.channel = { readyState: 'open', bufferedAmount: 0,
      addEventListener(name, fn) { listeners[name] = fn; }, send: payload => this.sent.push(payload),
      open() { listeners.open?.(); } }; return this.channel; }
    addTransceiver() {}
    async createOffer() { return {}; }
    async setLocalDescription() {}
    async setRemoteDescription() {}
    async getStats() { if (statsReject) throw Error(sensitive); return stats ? stats(this) : report(); }
    close() { this.closed = true; }
  }
  // Keep useCallback identities stable as React does for unchanged dependencies.
  react.useCallback = (fn, deps) => { const i = index++; const prev = hooks[i];
    if (!prev || deps.some((d, j) => d !== prev.deps[j])) hooks[i] = { deps, fn };
    return hooks[i].fn;
  };
  const clock = {
    setTimeout: (fn, ms) => { timers.set(++nextTimer, { fn, ms }); return nextTimer; },
    clearTimeout: id => timers.delete(id),
    setInterval: (fn, ms) => { intervals.set(++nextTimer, { fn, ms }); return nextTimer; },
    clearInterval: id => intervals.delete(id),
  };
  const diagnostic = load('lib/ice-diagnostics.ts', clock);
  if (rejectCapabilities) diagnostic.collectDecoderCapabilities = () => Promise.reject(Error('private'));
  const Component = load('components/ConsoleVideo.tsx', {
    AbortController, RTCPeerConnection: Peer, MediaStream: class {},
    URLSearchParams, ...(search === undefined ? {} : { window: { location: { search } }, navigator: { userAgent } }),
    ...clock, console: { debug: (...args) => logs.push(args) },
    Date: { now: () => time }, performance: { now: () => time }, crypto: require('node:crypto').webcrypto,
    fetch: async (url, init) => {
      calls.push({ url, init });
      if (peers.length) peers.at(-1).signal = init.signal;
      if (holdAnswer && String(url).endsWith('/webrtc')) await answerGate;
      const responseStatus = url.endsWith('/turn-usage') && usageFailures-- > 0 ? 503 : status;
      return { ok: responseStatus === 200, status: responseStatus, json: async () => ({ answer: {},
        ...(turn && url.endsWith('/webrtc-config') ? { turn_ticket: 'fake-ticket' } : {}) }) };
    },
    require: name => ({ react, 'react/jsx-runtime': { jsx: (type, props) => ({ type, props }), jsxs: (type, props) => ({ type, props }) },
      '@/lib/ice-diagnostics': diagnostic, '@/lib/api': { csrfToken: () => '' },
      '@/lib/reconnect-diagnostics': { recordReconnectEvent() {} },
      '@/lib/consoleConnectionText': load('lib/consoleConnectionText.ts'),
      '@/lib/webrtc-controls': { registerWebRtcControls: () => () => {} },
      '@/lib/tuning': { currentTuning: () => ({}), applyJitterTarget() {} },
    }[name] || {}),
  }).default;
  const props = { sessionId: 'test', token: 'test', muted: true, onToggleSound() {} };
  async function flush() {
    for (let n = 0; n < 8; n++) {
      if (dirty) { dirty = false; index = 0; tree = Component(props); const effects = pending; pending = []; effects.forEach(fn => fn()); }
      await new Promise(setImmediate);
    }
  }
  dirty = true; await flush();
  return {
    peers, logs, frames, element, events, flush, calls,
    sample: async ms => { time += ms; for (const timer of intervals.values()) timer.fn(); await flush(); },
    releaseAnswer: async () => { releaseAnswer(); await new Promise(setImmediate); await new Promise(setImmediate); },
    pendingTimers: ms => [...timers.values()].filter(timer => timer.ms === ms).length,
    render: async changes => { Object.assign(props, changes); dirty = true; await flush(); },
    retry: async () => {
      function find(node) {
        if (!node || typeof node !== 'object') return;
        if (node.props?.className === 'btn sm cv-retry') return node;
        for (const child of [node.props?.children].flat()) { const found = find(child); if (found) return found; }
      }
      find(tree).props.onClick(); await flush();
    },
    text: () => JSON.stringify(tree, (key, value) => key === 'ref' ? undefined : value),
    connected: async () => { const peer = peers.at(-1); peer.connectionState = 'connected'; peer.onconnectionstatechange(); await flush(); },
    tick: async ms => { const entries = [...timers]; for (const [id, timer] of entries) if (timer.ms === ms && timers.delete(id)) timer.fn(); await flush(); },
    frame: async () => { peers.at(-1).ontrack({ track: { kind: 'video' }, receiver: {} }); frames.get(1)(); await flush(); },
    cleanup: () => hooks.forEach(h => h?.cleanup?.()),
  };
}

test('tempos de sinalização, ICE, quadro e falha são registrados sem dados sensíveis', async t => {
  const m = await mount({ holdAnswer: true }); t.after(m.cleanup);
  await m.sample(2000); await m.releaseAnswer(); await m.flush();
  m.peers[0].iceConnectionState = 'connected'; m.peers[0].oniceconnectionstatechange();
  await m.sample(3000); await m.frame();
  const entries = m.logs.filter(x => x[0] === '[vídeo tempos]').map(x => x[1]);
  assert.ok(entries.some(x => x.etapa === 'sinalizacao' && x.tempo_ms === 2000 && x.tentativa === 1));
  assert.ok(entries.some(x => x.etapa === 'ice' && x.tempo_ms === 2000));
  assert.ok(entries.some(x => x.etapa === 'primeiro_quadro' && x.tempo_ms === 5000));
  m.peers[0].connectionState = 'failed'; m.peers[0].onconnectionstatechange(); await m.flush();
  assert.ok(m.logs.some(x => x[0] === '[vídeo tempos]' && x[1].motivo === 'conexao_falhou'));
  assert.doesNotMatch(JSON.stringify(m.logs), /candidate:|ufrag|Bearer|secret|192\.0|test/);
});

test('TURN: relatório repetido mantém ID e falha de envio preserva o peer ativo', async t => {
  const m = await mount({ turn: true, usageFailures: 1 });
  t.after(m.cleanup);
  await m.sample(60000);
  await m.sample(60000);
  const usage = m.calls.filter(c => c.url.endsWith('/turn-usage'));
  assert.equal(usage.length, 2);
  assert.equal(usage[0].init.headers['X-Turn-Report-ID'], usage[1].init.headers['X-Turn-Report-ID']);
  assert.deepEqual(JSON.parse(usage[0].init.body), { via_relay: false, bytes: 1024 });
  assert.equal(m.peers[0].closed, undefined);
});

test('TURN: ConsoleVideo envia uso periódico com token, final e diagnóstico relay sanitizado', async t => {
  let bytes = 1024;
  const m = await mount({ turn: true, stats: () => {
    const result = report();
    result.get('remote').candidateType = 'relay';
    result.get('rtp').bytesReceived = bytes;
    return result;
  } });
  t.after(m.cleanup);
  const offer = m.calls.find(c => c.url.endsWith('/webrtc'));
  assert.equal(JSON.parse(offer.init.body).offer.turn_ticket, 'fake-ticket');
  await m.sample(60000);
  let usage = m.calls.filter(c => c.url.endsWith('/turn-usage'));
  assert.equal(usage.length, 1);
  assert.equal(usage[0].init.headers['X-Input-Token'], 'test');
  assert.match(usage[0].init.headers['X-Turn-Report-ID'], /^[a-f0-9-]{36}$/);
  assert.deepEqual(JSON.parse(usage[0].init.body), { via_relay: true, bytes: 1024 });
  bytes += 512;
  m.peers[0].connectionState = 'failed';
  m.peers[0].onconnectionstatechange();
  await m.flush();
  usage = m.calls.filter(c => c.url.endsWith('/turn-usage'));
  assert.equal(usage.length, 2);
  assert.deepEqual(JSON.parse(usage[1].init.body), { via_relay: true, bytes: 512 });
  assert.match(JSON.stringify(m.logs.filter(x => x[0] === '[vídeo ICE]').at(-1)), /via relay/);
  assert.doesNotMatch(m.text() + JSON.stringify(m.logs), /fake-ticket|secret|Bearer|192\.0/);
});

for (const delayed of [false, true]) test(`coleta ${delayed ? 'lenta' : 'em microtask'} publica candidatos e par antes de fechar`, async t => {
  let resolveStats;
  const m = await mount({ stats: peer => delayed
    ? new Promise(resolve => { resolveStats = () => resolve(peer.closed ? null : report()); })
    : Promise.resolve().then(() => peer.closed ? null : report()) });
  t.after(m.cleanup);
  await m.tick(20000);
  if (delayed) {
    assert.equal(m.peers[0].closed, undefined);
    assert.equal(m.peers[0].signal.aborted, false);
    // Simula o relatório chegando depois de outros eventos do navegador.
    m.peers[0].connectionState = 'failed'; m.peers[0].onconnectionstatechange();
    resolveStats(); await m.flush();
  }
  assert.equal(m.peers[0].closed, true);
  assert.equal(m.peers[0].signal.aborted, true);
  assert.equal(m.pendingTimers(1500), 0);
  assert.match(m.text(), /Reconectando ao console/);
  assert.match(JSON.stringify(m.logs.filter(x => x[0] === '[vídeo ICE]').at(-1)), /candidatos local srflx, remoto host; par srflx\/host udp/);
  assert.doesNotMatch(m.text() + JSON.stringify(m.logs), /192\.0|2001:db8|candidate:|ufrag|Bearer|secret|token/);
  await m.tick(6000);
  assert.equal(m.peers.length, 2);
  assert.match(JSON.stringify(m.logs.filter(x => x[0] === '[vídeo ICE]').at(-1)), /par srflx\/host udp/);
});

test('getStats rejeitado usa apenas ICE e fecha sem aguardar timeout', async t => {
  const m = await mount({ statsReject: true }); t.after(m.cleanup);
  await m.tick(20000);
  assert.equal(m.peers[0].closed, true);
  assert.match(m.text(), /Reconectando ao console/);
  assert.match(JSON.stringify(m.logs.filter(x => x[0] === '[vídeo ICE]').at(-1)), /ICE checking; DTLS indisponível; candidatos local indisponível, remoto indisponível/);
  assert.doesNotMatch(m.text() + JSON.stringify(m.logs), /secret|Bearer/);
  await m.tick(6000); assert.equal(m.peers.length, 2);
});

test('getStats pendente expira em 1,5 s, mantém ICE e ignora relatório tardio', async t => {
  let resolveStats;
  const m = await mount({ stats: () => new Promise(resolve => { resolveStats = resolve; }) }); t.after(m.cleanup);
  await m.tick(20000);
  assert.equal(m.peers[0].closed, undefined);
  await m.tick(1500);
  assert.equal(m.peers[0].closed, true);
  assert.match(m.text(), /Reconectando ao console/);
  assert.match(JSON.stringify(m.logs.filter(x => x[0] === '[vídeo ICE]').at(-1)), /ICE checking; DTLS indisponível; candidatos local indisponível, remoto indisponível/);
  resolveStats(report()); await m.flush();
  assert.doesNotMatch(m.text(), /srflx/);
  await m.tick(6000); assert.equal(m.peers.length, 2);
});

test('getStats que nunca resolve libera cada retry e esgota exatamente oito tentativas', async t => {
  const m = await mount({ stats: () => new Promise(() => {}) }); t.after(m.cleanup);
  for (let i = 0; i < 8; i++) {
    await m.tick(20000);
    assert.equal(m.peers[i].closed, undefined);
    await m.tick(1500);
    assert.equal(m.peers[i].closed, true);
    assert.equal(m.pendingTimers(1500), 0);
    assert.match(JSON.stringify(m.logs.filter(x => x[0] === '[vídeo ICE]').at(-1)), /ICE checking; DTLS indisponível/);
    await m.tick(6000);
  }
  assert.equal(m.peers.length, 8);
  assert.match(m.text(), /Limite de 8/);
});

test('resumo é atualizado em cada falha durante retrying', async t => {
  let failStats = false;
  const m = await mount({ stats: () => failStats ? Promise.reject(Error(sensitive)) : report() }); t.after(m.cleanup);
  await m.tick(20000); await m.tick(6000);
  assert.match(JSON.stringify(m.logs.filter(x => x[0] === '[vídeo ICE]').at(-1)), /par srflx\/host udp/);
  failStats = true;
  m.peers[1].iceConnectionState = 'failed';
  await m.tick(20000);
  assert.match(m.text(), /Reconectando ao console/);
  assert.match(JSON.stringify(m.logs.filter(x => x[0] === '[vídeo ICE]').at(-1)), /ICE failed; DTLS indisponível/);
  assert.doesNotMatch(m.text(), /srflx/);
});

test('limpeza durante coleta não publica nem agenda retry da geração antiga', async t => {
  let resolveStats;
  const m = await mount({ stats: () => new Promise(resolve => { resolveStats = resolve; }) }); t.after(m.cleanup);
  await m.tick(20000);
  await m.render({ paused: true });
  assert.equal(m.pendingTimers(1500), 0);
  const snapshot = m.text(), logCount = m.logs.length;
  resolveStats(report()); await m.flush(); await m.tick(1500); await m.tick(6000);
  assert.equal(m.text(), snapshot);
  assert.equal(m.logs.length, logCount);
  assert.equal(m.peers.length, 1);
});

test('connected sem imagem esgota oito tentativas, orienta e não volta automaticamente', async t => {
  const m = await mount(); t.after(m.cleanup);
  for (let attempt = 1; attempt <= 8; attempt++) {
    await m.connected();
    assert.doesNotMatch(m.text(), /cv-sound/);
    await m.tick(20000);
    if (attempt < 8) assert.match(m.text(), /Reconectando ao console/);
    await m.tick(6000);
  }
  assert.equal(m.peers.length, 8);
  assert.match(m.text(), /Limite de 8 tentativas/);
  assert.match(m.text(), /Tentar de novo/);
  assert.match(m.text(), /Suporte/);
  assert.doesNotMatch(m.text(), /Wi-Fi|VPN|economia de dados/);
  assert.match(JSON.stringify(m.logs.filter(x => x[0] === '[vídeo ICE]').at(-1)), /srflx/);
  await m.connected(); await m.tick(20000); await m.tick(6000);
  assert.equal(m.peers.length, 8);
  assert.doesNotMatch(JSON.stringify(m.logs), /candidate:|ufrag|Bearer|192\.0|2001:db8/);
});

test('imagem real entra em live e renova o orçamento sem depender de awaitingVideo', async t => {
  const m = await mount(); t.after(m.cleanup);
  for (let i = 0; i < 7; i++) { await m.connected(); await m.tick(20000); await m.tick(6000); }
  await m.connected(); await m.frame();
  assert.match(m.text(), /cv-sound/);
  await m.tick(20000); assert.equal(m.peers.length, 8);
  m.peers.at(-1).connectionState = 'failed'; m.peers.at(-1).onconnectionstatechange(); await m.flush();
  assert.match(m.text(), /Reconectando ao console/);
  await m.tick(6000); assert.equal(m.peers.length, 9);
  for (let i = 0; i < 6; i++) { await m.tick(20000); await m.tick(6000); }
  assert.equal(m.peers.length, 15);
  assert.doesNotMatch(m.text(), /Limite de 8/);
  await m.tick(20000);
  assert.match(m.text(), /Limite de 8/);
});

test('falha de getStats mantém falha e diagnóstico seguro', async t => {
  const m = await mount({ statsReject: true }); t.after(m.cleanup);
  for (let i = 0; i < 8; i++) { await m.tick(20000); await m.tick(6000); }
  assert.match(m.text(), /Limite de 8 tentativas/);
  assert.doesNotMatch(m.text(), /Wi-Fi|VPN|economia de dados/);
  assert.doesNotMatch(JSON.stringify(m.logs), /secret|Bearer/);
});

test('quadro tardio e falhas duplicadas não renovam nem consomem duas vezes o orçamento', async t => {
  const m = await mount(); t.after(m.cleanup);
  m.peers[0].ontrack({ track: { kind: 'video' }, receiver: {} });
  const lateFrame = m.frames.get(1);
  await m.tick(20000);
  lateFrame();
  m.peers[0].connectionState = 'failed'; m.peers[0].onconnectionstatechange(); await m.flush();
  assert.doesNotMatch(m.text(), /cv-sound/);
  await m.tick(6000);
  for (let i = 0; i < 6; i++) { await m.tick(20000); await m.tick(6000); }
  assert.equal(m.peers.length, 8);
  assert.doesNotMatch(m.text(), /Limite de 8/);
  await m.tick(20000); assert.match(m.text(), /Limite de 8/);
});

test('orçamento esgotado persiste após pausa/geração; botão manual permite nova tentativa', async t => {
  const m = await mount(); t.after(m.cleanup);
  for (let i = 0; i < 8; i++) { await m.tick(20000); await m.tick(6000); }
  await m.render({ paused: true });
  await m.render({ paused: false, videoGeneration: 1 });
  await m.tick(6000);
  assert.equal(m.peers.length, 8);
  assert.match(m.text(), /Limite de 8 tentativas/);
  assert.doesNotMatch(m.text(), /Wi-Fi|VPN|economia de dados/);
  await m.retry(); assert.equal(m.peers.length, 9);
  await m.frame(); assert.match(m.text(), /cv-sound/);
});

test('navegador sem callback exige dados de quadro com dimensões válidas', async t => {
  const m = await mount({ legacy: true }); t.after(m.cleanup);
  await m.connected();
  m.events.get('loadeddata')(); await m.flush();
  assert.doesNotMatch(m.text(), /cv-sound/);
  Object.assign(m.element, { readyState: 2, videoWidth: 1280, videoHeight: 720 });
  m.events.get('loadeddata')(); await m.flush();
  assert.match(m.text(), /cv-sound/);
  await m.tick(20000); await m.tick(6000);
  assert.equal(m.peers.length, 1);
});

test('acesso revogado falha sem novas tentativas', async t => {
  const m = await mount({ status: 403 }); t.after(m.cleanup);
  assert.match(m.text(), /Sua sessão terminou/);
  await m.tick(20000); await m.tick(6000);
  assert.equal(m.peers.length, 0);
});

test('sinalização lenta (POST de ~12 s) não derruba a tentativa e o prazo de 20 s só começa após a resposta', async t => {
  const m = await mount({ holdAnswer: true }); t.after(m.cleanup);
  // Enquanto a resposta não chega só existe o prazo de sinalização (35 s), nunca o de 20 s.
  assert.equal(m.pendingTimers(20000), 0);
  assert.equal(m.pendingTimers(35000), 1);
  await m.tick(20000);
  assert.equal(m.peers.length, 1);
  assert.equal(m.peers[0].closed, undefined);
  await m.releaseAnswer();
  assert.equal(m.pendingTimers(35000), 0);
  assert.equal(m.pendingTimers(20000), 1);
  await m.tick(20000);
  assert.equal(m.peers[0].closed, true);
});

test('resposta que nunca chega falha em 35 s de sinalização e conta como tentativa', async t => {
  const m = await mount({ holdAnswer: true }); t.after(m.cleanup);
  await m.tick(35000);
  assert.equal(m.peers[0].closed, true);
  assert.match(m.text(), /Reconectando ao console/);
  assert.match(m.text(), /tentativa 1 de 8/, 'conta como a tentativa 1');
  await m.tick(6000);
  assert.equal(m.peers.length, 2);
});

test('primeiro quadro antes de a resposta ser aplicada não deixa timer pendente', async t => {
  const m = await mount({ holdAnswer: true }); t.after(m.cleanup);
  await m.frame();
  await m.releaseAnswer();
  assert.equal(m.pendingTimers(20000), 0);
  assert.equal(m.pendingTimers(35000), 0);
});

test('métricas ICE do navegador são uma lista permitida sem endereço ou credencial', () => {
  const { summarizeBrowserIce } = load('lib/ice-diagnostics.ts');
  const r = report();
  r.get('pair').currentRoundTripTime = 0.03;
  r.get('pair').availableIncomingBitrate = 1234567;
  r.get('rtp').jitterBufferDelay = 2;
  const result = summarizeBrowserIce(r);
  assert.equal(result.local, 'srflx');
  assert.equal(result.remote, 'host');
  assert.equal(result.currentRoundTripTime, 0.03);
  assert.equal(result.availableIncomingBitrate, 1234567);
  assert.equal(result.jitterBufferDelay, 2);
  assert.equal(JSON.stringify(result).includes(sensitive), false);
});

test('diagnóstico ICE sem diag=1 não coleta nem envia em Android, iPhone e desktop', async t => {
  for (const userAgent of ['Android Chrome', 'iPhone Safari', 'Windows Chrome']) {
    let collections = 0;
    const m = await mount({ search: '', userAgent, stats() { collections++; return report(); } });
    t.after(m.cleanup);
    m.peers[0].channel.open();
    await m.sample(10000);
    assert.equal(collections, 0);
    assert.deepEqual(m.peers[0].sent, []);
  }
});

test('diagnóstico ICE com diag=1 envia resumo sanitizado ao abrir e periodicamente', async t => {
  let collections = 0;
  const m = await mount({ search: '?diag=1', userAgent: 'Android Chrome', stats() { collections++; return report(); } });
  t.after(m.cleanup);
  m.peers[0].channel.open();
  await m.flush();
  assert.equal(collections, 1);
  await m.sample(10000);
  assert.equal(collections, 2);
  assert.equal(m.peers[0].sent.length, 2);
  assert.ok(m.peers[0].sent.every(payload => payload.startsWith('ice-diag:') && !payload.includes(sensitive)));
});

test('diagnóstico inclui pares e contagem mDNS sem endereços nem credenciais', () => {
  const { summarizeBrowserIce } = load('lib/ice-diagnostics.ts');
  const r = report();
  r.set('mdns', { type: 'local-candidate', candidateType: 'host', address: 'secret.local', port: 12345 });
  r.set('pair2', { type: 'candidate-pair', localCandidateId: 'mdns', remoteCandidateId: 'remote', state: 'failed',
    nominated: false, requestsSent: 4, responsesReceived: 0, bytesSent: 20, bytesReceived: 0, secret: sensitive });
  const result = summarizeBrowserIce(r);
  assert.equal(result.candidateCounts.mdns, 1);
  assert.equal(result.pairs.length, 2);
  assert.equal(result.pairs[1].state, 'failed');
  assert.equal(result.pairs[1].requestsSent, 4);
  const serialized = JSON.stringify(result);
  for (const secret of ['secret.local', '12345', sensitive]) assert.equal(serialized.includes(secret), false);
});

test('payload ICE limita pares e bytes com truncamento explícito', () => {
  const { summarizeBrowserIce, serializeBrowserIce } = load('lib/ice-diagnostics.ts');
  const r = report();
  for (let i = 0; i < 100; i++) r.set(`pair-${i}`, { type: 'candidate-pair', localCandidateId: 'local',
    remoteCandidateId: 'remote', state: 'succeeded', nominated: true, requestsSent: 999999999999999,
    responsesReceived: 999999999999999, bytesSent: 999999999999999, bytesReceived: 999999999999999,
    currentRoundTripTime: 999999999999999 });
  const summary = summarizeBrowserIce(r);
  assert.equal(summary.pairs.length, 64);
  assert.equal(summary.pairs_truncated, true);
  const payload = serializeBrowserIce(r);
  assert.ok(Buffer.byteLength(payload, 'utf8') <= 4096);
  const parsed = JSON.parse(payload.slice('ice-diag:'.length));
  assert.ok(parsed.pairs.length < 64);
  assert.equal(parsed.pairs_truncated, true);
});

test('decoder metrics and capabilities remain bounded and private', async () => {
  const { summarizeBrowserIce, collectDecoderCapabilities, serializeBrowserIce } = load('lib/ice-diagnostics.ts');
  const report = new Map([['v', { type: 'inbound-rtp', kind: 'video', framesReceived: 120, totalFreezesDuration: 2, powerEfficientDecoder: false, decoderImplementation: 'FFmpeg', frameWidth: 1280 }]]);
  const summary = summarizeBrowserIce(report);
  assert.equal(summary.framesReceived, 120);
  assert.equal(summary.powerEfficientDecoder, false);
  assert.equal(summary.decoderImplementation, 'FFmpeg');
  const device = await collectDecoderCapabilities({ hardwareConcurrency: 8, deviceMemory: 4, userAgentData: { platform: 'Android', getHighEntropyValues: async () => ({ model: 'POCO C85', secret: 'private' }) }, mediaCapabilities: { decodingInfo: async () => ({ supported: true, smooth: false, powerEfficient: true }) } });
  assert.equal(device.model, 'POCO C85');
  assert.equal(device['avc1.42001f'].smooth, false);
  assert.ok(Buffer.byteLength(serializeBrowserIce(report, device)) <= 4096);
  assert.ok(!JSON.stringify(device).includes('private'));
});

test('capabilities reject unsafe models and tolerate missing or rejecting APIs', async () => {
  const { collectDecoderCapabilities } = load('lib/ice-diagnostics.ts');
  for (const model of ['POCO C85\n', 'A'.repeat(33), 'abcdef12', 'AbCdEfGhIjKl', 'three free words', 'model12345678']) {
    const result = await collectDecoderCapabilities({ userAgentData: { getHighEntropyValues: async () => ({ model }) } });
    assert.equal(result.model, undefined, model);
  }
  const missing = await collectDecoderCapabilities({ hardwareConcurrency: 8 });
  assert.equal(missing.hardwareConcurrency, 8);
  const rejecting = await collectDecoderCapabilities({ mediaCapabilities: { decodingInfo: async () => { throw Error('private'); } } });
  assert.equal(rejecting['avc1.42001f'], undefined);
});

test('oversized device payload is never sent', () => {
  const { serializeBrowserIce } = load('lib/ice-diagnostics.ts');
  assert.equal(serializeBrowserIce(new Map(), { model: 'x'.repeat(4096) }), null);
});


test('falha inesperada nas capacidades mantém amostra e limpa timeout', async t => {
  const m = await mount({ search: '?diag=1', rejectCapabilities: true });
  t.after(m.cleanup);
  m.peers[0].channel.open();
  await m.flush();
  assert.equal(m.peers[0].sent.length, 1);
  assert.equal(m.pendingTimers(1500), 0);
  assert.ok(!m.peers[0].sent[0].includes('private'));
});
