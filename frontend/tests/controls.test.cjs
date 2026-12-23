const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load(file, globals = {}, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
  const context = { exports: {}, performance, require: name => {
    if (name === '@/lib/ice-diagnostics') return load('lib/ice-diagnostics.ts');
    if (name === '@/lib/video-diagnostics') return load('lib/video-diagnostics.ts');
    if (name === '@/lib/consoleConnectionText') return load('lib/consoleConnectionText.ts');
    if (name === '@/lib/reconnect-diagnostics') return { recordReconnectEvent() {} };
    if (name in imports) return imports[name];
    throw Error(`Unexpected import ${name}`);
  }, ...globals };
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020,
  } }).outputText, context);
  return context.exports;
}
const stateModule = load('lib/input-state.ts');

test('F1.1: toque curto permanece publicado por ao menos 40 ms; reset é imediato', () => {
  const state = new stateModule.ControlState(0, true);
  state.update({ type: 'button', name: 'cross', pressed: true });
  assert.deepEqual(JSON.parse(state.packet(0)).buttons, ['cross']);
  state.update({ type: 'button', name: 'cross', pressed: false });
  assert.deepEqual(JSON.parse(state.packet(20)).buttons, ['cross']);
  assert.deepEqual(JSON.parse(state.packet(39)).buttons, ['cross']);
  assert.deepEqual(JSON.parse(state.packet(40)).buttons, []);
  state.update({ type: 'button', name: 'circle', pressed: true });
  state.update({ type: 'button', name: 'circle', pressed: false });
  assert.deepEqual(JSON.parse(state.packet(50)).buttons, ['circle']);
  state.reset(51);
  assert.deepEqual(JSON.parse(state.packet(51)).buttons, []);
});

test('F1.1: watchdog centra mouse também em flush de botão; giro contínuo é preservado', () => {
  const state = new stateModule.ControlState(0, true);
  state.addMouse(8, -4, 1, 0);
  assert(JSON.parse(state.packet(16)).axes.right_x > 0);
  assert.equal(JSON.parse(state.packet(51, false)).axes.right_x, 0);
  assert.equal(JSON.parse(state.packet(64)).axes.right_x, 0);
  stateModule.configureMouse({ continuous: true });
  state.addMouse(8, 0, 1, 65);
  const held = JSON.parse(state.packet(80)).axes.right_x;
  assert(held > 0);
  assert.equal(JSON.parse(state.packet(160, false)).axes.right_x, held);
  stateModule.configureMouse(null);
});

test('F1.1: congestionamento recupera teclas físicas, soltura e blur impedem ressurreição', () => {
  const t = transport(false, false, true);
  const source = fs.readFileSync(path.join(__dirname, '../src/app/jogar/[sessionId]/page.tsx'), 'utf8');
  const ast = ts.createSourceFile('page.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const names = ['keyDown', 'keyUp', 'clearLocal', 'recoverKeys'];
  const handlers = {};
  function visit(node) {
    if (ts.isVariableDeclaration(node) && names.includes(node.name.getText(ast))) handlers[node.name.getText(ast)] = node.initializer.getText(ast);
    ts.forEachChild(node, visit);
  }
  visit(ast);
  const context = { exports: {}, physicalKeys: new Map(), held: new Set(), prev: { current: [] }, axes: { current: {} },
    padAxes: {}, AXES: [], codeToAction: { KeyW: 'forward', KeyX: 'cross' }, typing: () => false, isShortcut: () => false,
    document: { hidden: false, hasFocus: () => true }, press: (action, down) => {
      t.api.sendWebRtcControl('s', action === 'forward' ? { type: 'axis', name: 'left_y', value: down ? -1 : 0 }
        : { type: 'button', name: action, pressed: down });
    } };
  vm.runInNewContext(ts.transpileModule(names.map(name => `exports.${name} = ${handlers[name]};`).join('\n'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText, context);
  t.window.addEventListener('locaplay-input-reset', context.exports.clearLocal);
  t.window.addEventListener('locaplay-input-recovered', context.exports.recoverKeys);
  const key = code => ({ code, repeat: false, preventDefault() {} });
  context.exports.keyDown(key('KeyW'));
  context.exports.keyDown(key('KeyX'));
  t.channel.bufferedAmount = 2048; t.tick();
  assert.equal(context.physicalKeys.size, 2);
  context.exports.keyUp(key('KeyX'));
  t.channel.bufferedAmount = 0; t.tick(); t.tick();
  assert.equal(t.channel.packets.at(-1).axes.left_y, -1);
  assert.deepEqual(t.channel.packets.at(-1).buttons, []);
  t.channel.bufferedAmount = 2048; t.tick();
  context.exports.clearLocal(new Event('blur'));
  t.channel.bufferedAmount = 0; t.tick(); t.tick();
  assert.equal(t.channel.packets.at(-1).axes.left_y, 0);
  t.dispose();
});

test('BUG-003b: stick direito mantido repete o mesmo valor sem rampa', () => {
  const { api, channel, tick, dispose } = transport();
  api.sendWebRtcControl('s', { type: 'axis', name: 'right_x', value: .75 });
  api.sendWebRtcControl('s', { type: 'axis', name: 'right_y', value: -.5 });
  for (let i = 0; i < 100; i++) {
    tick();
    assert.equal(channel.packets.at(-1).axes.right_x, .75);
    assert.equal(channel.packets.at(-1).axes.right_y, -.5);
  }
  dispose();
});

test('mouse respeita cada sensibilidade, velocidades baixas/altas e amostragem', () => {
  const { mouseAxis } = stateModule;
  for (const pixels of [1, 10, 100, 10000]) {
    let last = 0;
    for (let sens = 1; sens <= 30; sens++) {
      const value = mouseAxis(pixels, sens / 10, 16);
      assert(value > last || (value === 1 && last === 1), `${pixels} pixels / sensibilidade ${sens/10}`);
      assert(value <= 1);
      assert.equal(mouseAxis(-pixels, sens / 10, 16), -value);
      assert.equal(mouseAxis(pixels * 2, sens / 10, 32), value);
      last = value;
    }
  }
  assert.equal(mouseAxis(0, 1, 16), 0);
});

function transport(fastMouse = false, fastAxes = false, robustControls = false) {
  const window = new EventTarget();
  let tick, intervalMs, now = 0;
  const timers = [];
  const api = load('lib/webrtc-controls.ts', {
    window, Event, performance: { now: () => now }, setInterval: (callback, ms) => { tick = callback; intervalMs = ms; return 1; }, clearInterval: () => {},
    setTimeout: (callback, ms) => { timers.push({ callback, at: now + ms }); return timers.length; },
    clearTimeout: id => { if (timers[id - 1]) timers[id - 1].callback = null; },
  }, { './input-state': stateModule });
  const channel = new EventTarget();
  channel.readyState = 'open'; channel.bufferedAmount = 0; channel.packets = [];
  channel.send = data => channel.packets.push(JSON.parse(data));
  const dispose = api.registerWebRtcControls('s', channel, fastMouse, fastAxes, robustControls);
  const run = ms => { now += ms; for (const t of timers) if (t.callback && t.at <= now) { const cb = t.callback; t.callback = null; cb(); } };
  return { api, channel, dispose, window, intervalMs, timers, run, advance: ms => { now += ms; }, tick: (ms = intervalMs) => { now += ms; tick(); } };
}

test('MEL-0062: varredura de fase mede espera média de 16 para 8 ms; off restaura 32 ms', () => {
  const waits = [[], []];
  for (const fast of [false, true]) {
    for (let phase = .5; phase < 32; phase++) {
      const t = transport(fast);
      assert.equal(t.intervalMs, fast ? 16 : 32);
      if (fast && phase >= 16) t.tick();
      t.advance(phase % t.intervalMs);
      const count = t.channel.packets.length;
      t.api.addWebRtcMouse('s', 8, 0, 1);
      assert.equal(t.channel.packets.length, count); // apenas acumula; nenhuma fila por evento
      const wait = t.intervalMs - phase % t.intervalMs;
      t.tick(wait);
      assert(t.channel.packets.at(-1).axes.right_x > 0);
      waits[Number(fast)].push(wait);
      t.dispose();
    }
  }
  assert.deepEqual(waits.map(values => values.reduce((a, b) => a + b, 0) / values.length), [16, 8]);
  assert.deepEqual(waits.map(values => Math.max(...values)), [31.5, 15.5]);
});

test('MEL-0062: mouse em 16 ms sem antecipar eixos de teclado/gamepad nem consumir pulsos', () => {
  const t = transport(true);
  t.api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: .5 });
  t.api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: 0 });
  t.api.addWebRtcMouse('s', 8, -4, 1);
  t.tick(16);
  assert.equal(t.channel.packets.at(-1).axes.right_x, stateModule.mouseAxis(8, 1, 16));
  assert.equal(t.channel.packets.at(-1).axes.right_y, stateModule.mouseAxis(-4, 1, 16));
  assert.equal(t.channel.packets.at(-1).axes.left_x, 0);
  t.tick(16);
  assert.equal(t.channel.packets.at(-1).axes.left_x, .5);
  assert.equal(t.channel.packets.at(-1).axes.right_x, 0);
  t.tick(16); // sem mouse: nenhum pacote adicional
  assert.equal(t.channel.packets.length, 3);
  t.tick(16);
  assert.equal(t.channel.packets.at(-1).axes.left_x, 0);
  t.dispose();
});

test('MEL-0062: modo rápido mantém velocidade, botões imediatos e centro em 16 ms', () => {
  const t = transport(true);
  for (let i = 0; i < 6; i++) {
    t.api.addWebRtcMouse('s', 16, 0, 1);
    t.api.sendWebRtcControl('s', { type: 'button', name: 'r2', pressed: true });
    t.tick(16);
    assert.equal(t.channel.packets.at(-1).axes.right_x, stateModule.mouseAxis(32, 1, 32));
    assert.deepEqual(t.channel.packets.at(-1).buttons, ['r2']);
  }
  t.tick(16);
  assert.equal(t.channel.packets.at(-1).axes.right_x, 0);
  t.dispose();
});

test('MEL-0062: reset e congestionamento não ressuscitam mouse rápido', () => {
  const t = transport(true);
  t.api.addWebRtcMouse('s', 8, 0, 1);
  t.tick(16);
  t.api.addWebRtcMouse('s', 8, 0, 1);
  t.api.resetWebRtcControls('s');
  t.tick(16);
  assert.equal(t.channel.packets.at(-1).axes.right_x, 0);
  t.api.addWebRtcMouse('s', 8, 0, 1);
  t.channel.bufferedAmount = 1025;
  t.tick(16);
  t.channel.bufferedAmount = 0;
  t.tick(16);
  assert.equal(t.channel.packets.at(-1).axes.right_x, 0);
  t.dispose();
});

test('MEL-0062: amostra intermediária restaura só o stick já publicado e preserva soltura', () => {
  const t = transport(true);
  t.api.sendWebRtcControl('s', { type: 'axis', name: 'right_x', value: -.5 });
  t.tick(); // sem mouse, não antecipa gamepad
  assert.equal(t.channel.packets.length, 1);
  t.tick();
  t.api.addWebRtcMouse('s', 8, 0, 1);
  t.tick();
  assert(t.channel.packets.at(-1).axes.right_x > 0);
  t.api.sendWebRtcControl('s', { type: 'axis', name: 'right_x', value: 0 });
  t.api.sendWebRtcControl('s', { type: 'button', name: 'r2', pressed: true });
  t.api.sendWebRtcControl('s', { type: 'button', name: 'r2', pressed: false });
  assert.deepEqual(t.channel.packets.at(-1).buttons, []);
  t.tick(); // sem mouse, volta ao estado de gamepad, agora solto
  assert.equal(t.channel.packets.at(-1).axes.right_x, 0);
  t.api.addWebRtcMouse('s', 2, 0, 1);
  t.tick(1); // janela < 8 ms não descarta pixels
  assert.equal(t.channel.packets.at(-1).axes.right_x, 0);
  t.tick(15);
  assert.equal(t.channel.packets.at(-1).axes.right_x, stateModule.mouseAxis(2, 1, 16));
  t.dispose();
});

test('dois sticks + gatilho + botão: um estado por tick, último valor e soltura repetida', () => {
  const { api, channel, tick, dispose } = transport();
  api.sendWebRtcControl('s', { type: 'button', name: 'r2', pressed: true });
  api.sendWebRtcControl('s', { type: 'button', name: 'cross', pressed: true });
  for (let sample = 1; sample <= 60; sample++) {
    for (const name of stateModule.CONTROL_AXES)
      api.sendWebRtcControl('s', { type: 'axis', name, value: sample/100 });
    tick();
  }
  assert.equal(channel.packets.length, 63); // inicial + 2 bordas + 60 estados
  assert.deepEqual(channel.packets.at(-1).buttons, ['r2', 'cross']);
  assert(Object.values(channel.packets.at(-1).axes).every(v => v === .6));
  api.resetWebRtcControls('s');
  const lostRelease = channel.packets.at(-1);
  tick(); // receptor recebe o próximo estado mesmo se a soltura anterior sumiu
  const recovered = channel.packets.at(-1);
  assert(recovered.seq > lostRelease.seq);
  assert.equal(recovered.buttons.length, 0);
  assert(Object.values(recovered.axes).every(v => v === 0));
  dispose();
});

test('canal fechado, congestionado e reconectado começam neutros e não guardam comandos antigos', () => {
  const { api, channel, tick, dispose, window } = transport();
  let resets = 0;
  window.addEventListener('locaplay-input-reset', () => resets++);
  api.sendWebRtcControl('s', { type: 'button', name: 'cross', pressed: true });
  channel.bufferedAmount = 2048; tick();
  assert.equal(api.sendWebRtcControl('s', { type: 'axis', name: 'right_x', value: 1 }), false);
  channel.bufferedAmount = 0; tick();
  assert.equal(channel.packets.at(-1).buttons.length, 0);
  channel.readyState = 'closed'; channel.dispatchEvent(new Event('close'));
  assert.equal(api.sendWebRtcControl('s', { type: 'button', name: 'cross', pressed: true }), false);
  channel.readyState = 'open'; channel.dispatchEvent(new Event('open'));
  assert.equal(channel.packets.at(-1).buttons.length, 0);
  assert(resets >= 3);
  dispose();
});

test('PS e Touchpad nunca entram no estado enviado', () => {
  const state = new stateModule.ControlState();
  for (const name of ['ps', 'home', 'guide', 'touchpad', 'touchpad_settings'])
    state.update({ type: 'button', name, pressed: true });
  assert.equal(JSON.parse(state.packet()).buttons.length, 0);
  assert.equal(stateModule.isPlayerButtonBlocked('share', false), true);
  assert.equal(stateModule.isPlayerButtonBlocked('share', true), false);
});

// Executa os handlers reais do componente com refs/efeitos isolados, sem runner React.
function touch() {
  const window = new EventTarget();
  let effects = [], refs = [];
  const react = {
    useRef: value => { const ref = { current: value }; refs.push(ref); return ref; },
    useEffect: callback => effects.push(callback),
    useState: value => [value, () => {}],
    useCallback: fn => fn,
  };
  const jsx = (type, props) => ({ type, props });
  const module = load('components/TouchGamepad.tsx', { window, navigator: {}, Event }, {
    react, 'react/jsx-runtime': { jsx, jsxs: jsx },
    'lucide-react': { Mic: () => null, MicOff: () => null, X: () => null, HelpCircle: () => null, Lock: () => null, Settings: () => null },
    '@/lib/stick-curve': load('lib/stick-curve.ts'),
    '@/lib/touch-prefs': { ...load('lib/touch-prefs.ts', {}, { react }), useL3R3Input: () => 'doubletap' },
    '@/components/L3R3Picker': { default: () => null },
  });
  const sent = [];
  const send = c => sent.push(c);
  const root = module.default({ send, shareOn: false });
  function find(node, name) {
    if (!node || typeof node !== 'object') return;
    if (node.type?.name === name) return node;
    for (const child of [node.props?.children].flat(Infinity)) {
      const result = find(child, name); if (result) return result;
    }
  }
  function render(name) {
    effects = []; refs = [];
    const component = find(root, name);
    const node = component.type(component.props);
    const target = {
      setPointerCapture() {}, hasPointerCapture: () => true,
      getBoundingClientRect: () => ({ left: 0, top: 0, width: 100 }),
    };
    refs.forEach(ref => { if (ref.current === null && name === 'Stick' && refs.indexOf(ref) < 2)
      ref.current = { ...target, style: {} }; });
    const cleanups = effects.map(effect => effect());
    const event = (pointerId, clientX = 100) => ({ pointerId, clientX, clientY: 50,
      preventDefault() {}, currentTarget: target });
    return { node, event, cleanup: () => cleanups.forEach(fn => fn?.()) };
  }
  return { render, sent, window };
}

test('multitoque: dedo alheio não solta stick; lostpointercapture centra os dois eixos', () => {
  const { render, sent } = touch();
  const { node, event, cleanup } = render('Stick');
  node.props.onPointerDown(event(1));
  node.props.onPointerUp(event(2));
  assert.equal(sent.length, 2);
  node.props.onPointerMove(event(1, 73)); // última amostra sem aguardar 33 ms
  assert.equal(sent.at(-2).value, .46);
  node.props.onLostPointerCapture(event(1));
  assert(sent.slice(-2).every(c => c.value === 0));
  cleanup();
});

test('ocultar/desmontar e reset de foco soltam botão e invalidam seu pointerId', () => {
  const { render, sent, window } = touch();
  const { node, event, cleanup } = render('Btn');
  node.props.onPointerDown(event(1));
  node.props.onPointerDown(event(2));
  node.props.onPointerCancel(event(2));
  assert.equal(sent.length, 1);
  window.dispatchEvent(new Event('locaplay-input-reset'));
  assert.equal(sent.at(-1).pressed, false);
  node.props.onPointerDown(event(3));
  cleanup();
  assert.equal(sent.at(-1).pressed, false);
});

test('blur, aba oculta, rotação, tela cheia, desconexão e teardown neutralizam o estado', () => {
  const { installInputSafety, ControlState } = stateModule;
  const window = new EventTarget();
  const document = new EventTarget(); document.hidden = false;
  const state = new ControlState();
  const cleanup = installInputSafety(window, document, () => state.reset());
  for (const [target, event] of [[window, 'blur'], [window, 'pagehide'], [window, 'orientationchange'],
    [window, 'gamepaddisconnected'], [document, 'fullscreenchange'], [document, 'visibilitychange']]) {
    state.update({ type: 'button', name: 'r2', pressed: true });
    state.update({ type: 'axis', name: 'left_x', value: 1 });
    document.hidden = true;
    target.dispatchEvent(new Event(event));
    const packet = JSON.parse(state.packet());
    assert.equal(packet.buttons.length, 0, event);
    assert.equal(packet.axes.left_x, 0, event);
  }
  state.update({ type: 'button', name: 'r2', pressed: true });
  cleanup();
  assert.equal(JSON.parse(state.packet()).buttons.length, 0);
});

test('fechar somente o DataChannel agenda a reconexão do ConsoleVideo', async () => {
  const effects = [], phases = [], timers = [];
  let channel;
  class Connection {
    constructor() { this.iceGatheringState = 'complete'; this.localDescription = { sdp: 'test' }; }
    createDataChannel(name, options) {
      assert.equal(name, 'locaplay-controls');
      assert.equal(options.ordered, false);
      assert.equal(options.maxRetransmits, 0);
      channel = new EventTarget(); return channel;
    }
    addTransceiver() {}
    async createOffer() { return {}; }
    async setLocalDescription() {}
    async setRemoteDescription() {}
    close() {}
  }
  const react = {
    useRef: current => ({ current }), useCallback: fn => fn,
    useState: initial => [initial, value => phases.push(value)],
    useEffect: fn => effects.push(fn),
  };
  const jsx = (type, props) => ({ type, props });
  const module = load('components/ConsoleVideo.tsx', {
    RTCPeerConnection: Connection, AbortController,
    fetch: async () => ({ ok: true, json: async () => ({ ice_servers: [], answer: {} }) }),
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; }, clearTimeout() {},
  }, {
    react, 'react/jsx-runtime': { jsx, jsxs: jsx },
    'lucide-react': { Loader2: 'i', RefreshCw: 'i', Volume2: 'i', VolumeX: 'i' },
    '@/lib/api': { csrfToken: () => '' }, '@/lib/tuning': { currentTuning: () => ({ jitterMs: null }), applyJitterTarget: () => {} }, '@/lib/webrtc-controls': { registerWebRtcControls: () => () => {} },
  });
  module.default({ sessionId: 's', token: 't', muted: true, onToggleSound() {} });
  const cleanups = effects.map(effect => effect());
  await new Promise(resolve => setImmediate(resolve));
  channel.dispatchEvent(new Event('close'));
  assert(phases.includes('retrying'));
  assert(timers.some(timer => timer.ms === 6000));
  cleanups.forEach(fn => fn?.());
});

test('sessão real sem canal não usa HTTP; simulador mantém sua rota e Share bloqueado', async () => {
  const source = fs.readFileSync(path.join(__dirname, '../src/app/jogar/[sessionId]/page.tsx'), 'utf8');
  const ast = ts.createSourceFile('page.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  let sendSource;
  function visit(node) {
    if (ts.isVariableDeclaration(node) && node.name.getText(ast) === 'send')
      sendSource = node.initializer.arguments[0].getText(ast);
    ts.forEachChild(node, visit);
  }
  visit(ast);
  assert(sendSource);
  const calls = [], warnings = [];
  const context = {
    exports: {}, token: 'test', sessionId: 's', inputAllowedRef: { current: true }, shareOn: false,
    s: { simulated: false }, sendWebRtcControl: () => false,
    isPlayerButtonBlocked: stateModule.isPlayerButtonBlocked,
    setInputStatus() {}, setToken() {}, reload() {}, warnBlocked: name => warnings.push(name),
    ApiError: Error, api: async (...args) => calls.push(args),
  };
  vm.runInNewContext(ts.transpileModule(`exports.send = ${sendSource}`, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText, context);
  context.exports.send({ type: 'axis', name: 'right_x', value: .8 });
  assert.equal(calls.length, 0);
  context.exports.send({ type: 'button', name: 'share', pressed: true });
  assert.deepEqual(warnings, ['Share']);
  context.s.simulated = true;
  context.exports.send({ type: 'button', name: 'cross', pressed: true });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], '/sessions/s/input');
});

function oldMouseAxis(pixels, sensitivity, duration) {
  const movement = Math.abs(pixels) * .012 * sensitivity * 64 / duration;
  return Math.round(Math.sign(pixels) * (.12 + .88 * movement / (1 + movement)) * 100) / 100;
}

test('FPS60: indicador usa getStats e quadros decodificados; limite recebido do agente é preservado', async () => {
  const effects = [], stats = [], states = [];
  let tick, now = 2000;
  let inbound = { type: 'inbound-rtp', kind: 'video', framesPerSecond: 23, framesDecoded: 60 };
  const warning = 'Limitado a 30 FPS: o codec H.264 negociado suporta até 720p30 neste agente.';
  class Connection {
    constructor() { this.iceGatheringState = 'complete'; this.localDescription = { sdp: 'test' }; }
    createDataChannel() { return new EventTarget(); }
    addTransceiver() {}
    async createOffer() { return {}; }
    async setLocalDescription() {}
    async setRemoteDescription() {}
    async getStats() { return new Map(inbound ? [['video', inbound]] : []); }
    close() {}
  }
  const jsx = (type, props) => ({ type, props });
  const module = load('components/ConsoleVideo.tsx', {
    RTCPeerConnection: Connection, AbortController,
    performance: { now: () => now },
    fetch: async () => ({ ok: true, json: async () => ({ ice_servers: [], answer: {}, message: warning }) }),
    setInterval: fn => { tick = fn; return 1; }, clearInterval() {}, clearTimeout() {},
    setTimeout(fn, ms) { assert.ok([20000, 35000].includes(ms), 'prazo de sinalização/primeiro quadro'); return 1; },
  }, {
    react: {
      useRef: current => ({ current }), useCallback: fn => fn,
      useState: initial => [initial === 'connecting' ? 'live' : initial, value => states.push(value)],
      useEffect: fn => effects.push(fn),
    },
    'react/jsx-runtime': { jsx, jsxs: jsx },
    'lucide-react': { Loader2: 'i', RefreshCw: 'i', Volume2: 'i', VolumeX: 'i' },
    '@/lib/api': { csrfToken: () => '' }, '@/lib/tuning': { currentTuning: () => ({ jitterMs: null }), applyJitterTarget: () => {} }, '@/lib/webrtc-controls': { registerWebRtcControls: () => () => {} },
  });
  module.default({ sessionId: 's', token: 't', muted: true, onToggleSound() {}, onStats: s => stats.push(s) });
  const cleanups = effects.map(effect => effect());
  await new Promise(resolve => setImmediate(resolve));
  assert(states.includes(warning));
  await tick();
  assert.equal(stats.at(-1).fps, 23);
  inbound = { type: 'inbound-rtp', kind: 'video', framesDecoded: 90 };
  now = 4000;
  await tick();
  assert.equal(stats.at(-1).fps, 15);
  inbound = null;
  await tick();
  assert.equal(stats.at(-1).fps, null);
  cleanups.forEach(fn => fn?.());
});

test('R1: padrão não fica mais lento que a curva antiga nas velocidades comuns', () => {
  for (const speed of [.03125, .125, .5, 1, 2, 4, 8, 32]) {
    const previous = oldMouseAxis(speed * 32, 1, 32);
    assert(stateModule.mouseAxis(speed * 32, 1, 32) >= previous, `velocidade ${speed}: anterior ${previous}`);
  }
});

test('R1: padrão e sensibilidades altas alcançam deflexão total, ganho baixo segue distinto', () => {
  for (const sens of [1, 2, 3]) assert.equal(stateModule.mouseAxis(3200, sens, 32), 1);
  assert(stateModule.mouseAxis(8, .1, 32) < stateModule.mouseAxis(8, .5, 32));
  assert(stateModule.mouseAxis(8, .5, 32) < stateModule.mouseAxis(8, 1, 32));
});

test('R2: toque de eixo menor que 32 ms aparece uma vez antes do centro', () => {
  const { api, channel, tick, dispose } = transport();
  api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: 1 });
  api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: 0 });
  tick();
  assert.equal(channel.packets.at(-1).axes.left_x, 1);
  tick();
  assert.equal(channel.packets.at(-1).axes.left_x, 0);
  dispose();
});

test('R2: amostra de mouse de meia janela não pode sumir antes do envio', () => {
  const { api, channel, tick, dispose } = transport();
  const movement = stateModule.mouseAxis(8, 1, 16);
  api.sendWebRtcControl('s', { type: 'axis', name: 'right_x', value: movement });
  api.sendWebRtcControl('s', { type: 'axis', name: 'right_x', value: 0 });
  tick();
  assert(channel.packets.at(-1).axes.right_x > 0);
  dispose();
});

test('R2: mouse soma todos os eventos e usa a duração inteira entre envios', () => {
  const { api, channel, tick, dispose } = transport();
  api.addWebRtcMouse('s', 3, 0, 1);
  api.addWebRtcMouse('s', 5, 0, 1);
  tick();
  assert.equal(channel.packets.at(-1).axes.right_x, stateModule.mouseAxis(8, 1, 32));
  assert.notEqual(channel.packets.at(-1).axes.right_x, stateModule.mouseAxis(8, 1, 16));
  tick();
  assert.equal(channel.packets.at(-1).axes.right_x, 0);
  dispose();
});

test('R2: handler real de mouse conserva movimento de 5–12 ms até o envio de 32 ms', () => {
  const { api, channel, tick, advance, dispose } = transport();
  const source = fs.readFileSync(path.join(__dirname, '../src/app/jogar/[sessionId]/page.tsx'), 'utf8');
  const ast = ts.createSourceFile('page.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  let handler;
  function visit(node) {
    if (ts.isVariableDeclaration(node) && node.name.getText(ast) === 'mouseMove') handler = node.initializer.getText(ast);
    ts.forEachChild(node, visit);
  }
  visit(ast);
  const surface = {};
  const document = { hidden: false, hasFocus: () => true, pointerLockElement: surface };
  const context = { exports: {}, sessionId: 's', screen: { current: surface }, document,
    bindings: { mouse_look: true, mouse_sensitivity: 1 }, addWebRtcMouse: api.addWebRtcMouse };
  vm.runInNewContext(ts.transpileModule(`exports.move = ${handler}`, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText, context);
  advance(5); context.exports.move({ movementX: 3, movementY: -2 });
  advance(7); context.exports.move({ movementX: 5, movementY: -2 });
  tick(20);
  assert.equal(channel.packets.length, 2);
  assert.equal(channel.packets.at(-1).axes.right_x, stateModule.mouseAxis(8, 1, 32));
  assert.equal(channel.packets.at(-1).axes.right_y, stateModule.mouseAxis(-4, 1, 32));
  document.hidden = true;
  context.exports.move({ movementX: 50, movementY: 50 });
  tick();
  assert.equal(channel.packets.at(-1).axes.right_x, 0);
  dispose();
});

test('R3: botao nao fecha a janela e o tick usa todos os pixels acumulados', () => {
  const { api, channel, advance, tick, dispose } = transport();
  advance(8); api.addWebRtcMouse('s', 4, 0, 1);
  advance(4); api.sendWebRtcControl('s', { type: 'button', name: 'cross', pressed: true });
  assert.equal(channel.packets.at(-1).axes.right_x, 0);
  advance(6); api.addWebRtcMouse('s', 3, 0, 1);
  tick(14);
  assert.equal(channel.packets.at(-1).axes.right_x, stateModule.mouseAxis(7, 1, 32));
  tick();
  assert.equal(channel.packets.at(-1).axes.right_x, 0);
  dispose();
});

test('R2: rajada local não aumenta os envios; reset apaga pixels e pulso de eixo pendentes', () => {
  const { api, channel, tick, dispose } = transport();
  for (let i = 0; i < 4000; i++) api.addWebRtcMouse('s', .01, .01, 1);
  api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: 1 });
  api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: 0 });
  assert.equal(channel.packets.length, 1);
  tick();
  assert.equal(channel.packets.length, 2);
  assert.equal(channel.packets.at(-1).axes.left_x, 1);
  assert(channel.packets.at(-1).axes.right_x > 0);
  api.addWebRtcMouse('s', 40, 40, 1);
  api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: 1 });
  api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: 0 });
  api.resetWebRtcControls('s');
  assert(Object.values(channel.packets.at(-1).axes).every(v => v === 0));
  tick();
  assert(Object.values(channel.packets.at(-1).axes).every(v => v === 0));
  dispose();
});

test('R1: tabela de velocidades e sensibilidades preserva resposta e teto físico', () => {
  for (const speed of [0, .03125, .125, .5, 1, 2, 4, 8, 32, 64]) {
    for (const sensitivity of [.1, .5, 1, 2, 3]) {
      const current = stateModule.mouseAxis(speed * 32, sensitivity, 32);
      assert(current >= oldMouseAxis(speed * 32, sensitivity, 32), `v=${speed}, s=${sensitivity}`);
      assert(current <= 1);
    }
  }
  for (const sensitivity of [.1, .5, 1, 2, 3]) {
    assert.equal(stateModule.mouseAxis(3200, sensitivity, 32), 1);
  }
});

test('R3: clique em menos de 1 ms nao antecipa a amostra de mouse', () => {
  const { api, channel, advance, tick, dispose } = transport();
  advance(.25); api.addWebRtcMouse('s', .25, 0, 1);
  advance(.25); api.sendWebRtcControl('s', { type: 'button', name: 'cross', pressed: true });
  assert.equal(channel.packets.at(-1).axes.right_x, 0);
  tick(31.5);
  assert.equal(channel.packets.at(-1).axes.right_x, stateModule.mouseAxis(.25, 1, 32));
  dispose();
});

function steadyAim() {
  const t = transport();
  t.advance(1); t.api.addWebRtcMouse('s', 8, -8, 1);
  for (let i = 0; i < 3; i++) { t.advance(8); t.api.addWebRtcMouse('s', 8, -8, 1); }
  t.tick(7); // t=32; quatro relatórios, velocidade média 1 px/ms
  return t;
}

for (const report of [false, true]) {
  test(`R3: clique após 1 ms ${report ? 'com' : 'sem'} relatório repete a mira`, () => {
    const { api, channel, advance, tick, dispose } = steadyAim();
    const aim = channel.packets.at(-1).axes.right_x;
    assert.equal(aim, stateModule.mouseAxis(32, 1, 32));
    advance(1);
    if (report) api.addWebRtcMouse('s', 8, -8, 1);
    for (const pressed of [true, false, true, false]) {
      api.sendWebRtcControl('s', { type: 'button', name: 'r2', pressed });
      const packet = channel.packets.at(-1);
      assert.equal(packet.axes.right_x, aim);
      assert.equal(packet.axes.right_y, -aim);
      assert.equal(packet.buttons.includes('r2'), pressed);
    }
    tick(31);
    assert.equal(channel.packets.at(-1).axes.right_x, report ? stateModule.mouseAxis(8, 1, 32) : 0);
    dispose();
  });
}

test('R3: cliques em sequência não consomem pixels nem mudam a duração do tick', () => {
  const { api, channel, advance, tick, dispose } = steadyAim();
  const aim = channel.packets.at(-1).axes.right_x;
  for (let i = 0; i < 4; i++) {
    advance(i === 0 ? 1 : 7); api.addWebRtcMouse('s', 8, -8, 1);
    advance(1); api.sendWebRtcControl('s', { type: 'button', name: 'r2', pressed: i % 2 === 0 });
    assert.equal(channel.packets.at(-1).axes.right_x, aim);
  }
  tick(6); // t=64
  assert.equal(channel.packets.at(-1).axes.right_x, aim);
  dispose();
});

test('R3: tick adiantado não gera pico; tick atrasado usa a janela acumulada inteira', () => {
  const { api, channel, advance, tick, dispose } = steadyAim();
  const aim = channel.packets.at(-1).axes.right_x;
  advance(1); api.addWebRtcMouse('s', 8, -8, 1);
  tick(1); // t=34, callback antecipado/catch-up não pode fechar janela de 2 ms
  assert.equal(channel.packets.at(-1).axes.right_x, aim);
  advance(7); api.addWebRtcMouse('s', 8, -8, 1); // 41
  advance(8); api.addWebRtcMouse('s', 8, -8, 1); // 49
  advance(8); api.addWebRtcMouse('s', 8, -8, 1); // 57
  tick(7); // t=64
  assert.equal(channel.packets.at(-1).axes.right_x, aim);
  for (let i = 0; i < 8; i++) {
    advance(i === 0 ? 1 : 8); api.addWebRtcMouse('s', 8, -8, 1);
  }
  tick(7); // t=128; janela de 64 ms, 64 px
  assert.equal(channel.packets.at(-1).axes.right_x, aim);
  tick(1); // callback de catch-up sem relatório também não zera a mira
  assert.equal(channel.packets.at(-1).axes.right_x, aim);
  api.resetWebRtcControls('s');
  assert(Object.values(channel.packets.at(-1).axes).every(v => v === 0));
  dispose();
});

test('R3: soltura do botão sai imediatamente, reset neutraliza mouse e apaga pixels pendentes', () => {
  const { api, channel, advance, tick, dispose } = steadyAim();
  const aim = channel.packets.at(-1).axes.right_x;
  advance(1); api.addWebRtcMouse('s', 8, -8, 1);
  api.sendWebRtcControl('s', { type: 'button', name: 'r2', pressed: true });
  api.sendWebRtcControl('s', { type: 'button', name: 'r2', pressed: false });
  assert.equal(channel.packets.at(-1).buttons.includes('r2'), false);
  assert.equal(channel.packets.at(-1).axes.right_x, aim);
  api.resetWebRtcControls('s');
  assert(Object.values(channel.packets.at(-1).axes).every(v => v === 0));
  tick();
  assert(Object.values(channel.packets.at(-1).axes).every(v => v === 0));
  dispose();
});

test('R3: jitter de -1/+1 ms no timer conserva a janela e não produz pico na mira', () => {
  const { api, channel, advance, tick, dispose } = steadyAim();
  const aim = channel.packets.at(-1).axes.right_x;
  for (let i = 0; i < 4; i++) {
    advance(i === 0 ? 1 : 8); api.addWebRtcMouse('s', 8, -8, 1);
  }
  tick(6); // t=63: 31 ms desde a amostra, fechar normalmente
  assert.equal(channel.packets.at(-1).axes.right_x, stateModule.mouseAxis(32, 1, 31));
  for (let i = 0; i < 4; i++) {
    advance(i === 0 ? 2 : 8); api.addWebRtcMouse('s', 8, -8, 1);
  }
  tick(8); // t=97: 34 ms desde a amostra anterior, 32 pixels
  const value = channel.packets.at(-1).axes.right_x;
  assert.equal(value, stateModule.mouseAxis(32, 1, 34));
  assert(Math.abs(value - aim) < .02);
  advance(1); api.sendWebRtcControl('s', { type: 'button', name: 'r2', pressed: true });
  assert.equal(channel.packets.at(-1).axes.right_x, value);
  dispose();
});

test('R4: timer oscilante amostra cada tick e o primeiro tick sem movimento centra', () => {
  const { api, channel, advance, tick, dispose } = transport();
  const times = [34, 64, 97.5, 128.2, 162, 192, 225.5, 256.2, 289.8];
  let now = 0, previousTick = 0, nextReport = 8;
  for (const at of times) {
    let pixels = 0;
    while (nextReport <= at && nextReport < 200) {
      advance(nextReport - now); now = nextReport;
      api.addWebRtcMouse('s', 8, -8, 1);
      pixels += 8; nextReport += 8;
    }
    tick(at - now); now = at;
    const packet = channel.packets.at(-1);
    const expected = pixels ? stateModule.mouseAxis(pixels, 1, at - previousTick) : 0;
    assert.equal(packet.axes.right_x, expected, `tick ${at} não pode reutilizar a amostra anterior`);
    assert.equal(packet.axes.right_y, pixels ? -expected : 0);
    if (at < 200) assert(Math.abs(expected - stateModule.mouseAxis(32, 1, 32)) < .03);
    else assert.equal(packet.axes.right_x, 0, 'primeiro tick após parar em 200 ms já está neutro');
    previousTick = at;
  }
  assert.equal(channel.packets.length, times.length + 1);
  dispose();
});

test('R4: tick muito atrasado fecha toda a janela e próximo tick de 30 ms já centra', () => {
  const { api, channel, advance, tick, dispose } = steadyAim();
  const aim = channel.packets.at(-1).axes.right_x;
  // Relatórios em 33..1025 ms: 125 x 8 pixels, janela de 1000 ms.
  for (let i = 0; i < 125; i++) {
    advance(i === 0 ? 1 : 8); api.addWebRtcMouse('s', 8, -8, 1);
  }
  tick(7); // t=1032
  assert.equal(channel.packets.at(-1).axes.right_x, aim);
  tick(30); // t=1062, janela normal ligeiramente menor que 32 ms
  assert.equal(channel.packets.at(-1).axes.right_x, 0);
  assert.equal(channel.packets.at(-1).axes.right_y, 0);
  dispose();
});

test('R4: callbacks minúsculos acumulam pixels, amostram aos 8 ms e centram no tick seguinte', () => {
  const { api, channel, advance, tick, dispose } = steadyAim();
  const prior = channel.packets.at(-1).axes.right_x;
  advance(1); api.addWebRtcMouse('s', 2, -2, 1);
  tick(2); // t=35: janela de 3 ms
  assert.equal(channel.packets.at(-1).axes.right_x, prior);
  tick(2); // t=37: janela de 5 ms, pixels ainda pendentes
  assert.equal(channel.packets.at(-1).axes.right_x, prior);
  tick(3); // t=40: janela de 8 ms fecha, usando os mesmos 2 pixels
  const sampled = stateModule.mouseAxis(2, 1, 8);
  assert.equal(channel.packets.at(-1).axes.right_x, sampled);
  assert.equal(channel.packets.at(-1).axes.right_y, -sampled);
  advance(1); api.sendWebRtcControl('s', { type: 'button', name: 'r2', pressed: true });
  assert.equal(channel.packets.at(-1).axes.right_x, sampled);
  tick(7); // t=48: 8 ms, sem pixels, centro imediato
  assert.equal(channel.packets.at(-1).axes.right_x, 0);
  dispose();
});

test('MEL-0116: curva, zona morta e ganho do mouse', () => {
  const { mouseAxis, stickResponse, normalizeMouseMode, MOUSE_SENSITIVITY_MAX } = stateModule;
  assert.equal(MOUSE_SENSITIVITY_MAX, 6);
  // 10 px em 16 ms a 1x passa de 0,6; a 3x quase satura
  assert(mouseAxis(10, 1, 16) > .6);
  assert(mouseAxis(10, 3, 16) > .9);
  assert.equal(mouseAxis(3200, 6, 32), 1);
  const mode = normalizeMouseMode({ curve: 'padrao', deadzone: .2 });
  assert.equal(stickResponse(0, mode), 0);
  assert(stickResponse(.01, mode) >= .2, 'antideadzone vence a zona morta do jogo');
  assert.equal(stickResponse(1, mode), 1);
  const prec = normalizeMouseMode({ curve: 'precisao', deadzone: .1 }), fast = normalizeMouseMode({ curve: 'rapida', deadzone: .1 });
  assert(stickResponse(.5, prec) < stickResponse(.5, fast));
  assert.deepEqual({ ...normalizeMouseMode({ curve: 'x', deadzone: 9, continuous: 'sim' }) }, { curve: 'padrao', deadzone: .25, continuous: false });
});

test('MEL-0116: giro contínuo mantém a câmera até recentrar, reset zera', () => {
  const { ControlState, configureMouse } = stateModule;
  try {
    const state = new ControlState(0);
    configureMouse({ curve: 'padrao', deadzone: .12, continuous: true });
    state.addMouse(125, 0, 1);               // metade da deflexão (250 px a 1x)
    const first = JSON.parse(state.packet(32)).axes.right_x;
    assert(first > .12 && first < 1);
    const held = JSON.parse(state.packet(64)).axes.right_x;   // sem novo movimento: continua girando
    assert.equal(held, first);
    assert.equal(state.hasMouse(), true);
    state.addMouse(-125, 0, 1);              // lado oposto recentraliza
    assert.equal(JSON.parse(state.packet(96)).axes.right_x, 0);
    state.addMouse(300, 0, 1);               // satura em 1
    assert.equal(JSON.parse(state.packet(128)).axes.right_x, 1);
    state.reset(160);
    assert.equal(JSON.parse(state.packet(192)).axes.right_x, 0);
  } finally { configureMouse(null); }
});

test('MEL-0132: eixorapido desligado mantém eixo para o próximo tick de 32 ms', () => {
  const t = transport(false, false);
  const before = t.channel.packets.length;
  t.api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: .6 });
  assert.equal(t.channel.packets.length, before);
  assert.equal(t.timers.length, 0);
  t.tick();
  assert.equal(t.channel.packets.at(-1).axes.left_x, .6);
  t.dispose();
});

test('MEL-0132: eixorapido envia a mudança logo, com intervalo mínimo de 8 ms e último valor vencendo', () => {
  const t = transport(false, true);
  t.advance(100);
  const base = t.channel.packets.length;
  t.api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: .3 });
  assert.equal(t.channel.packets.length, base + 1);           // sem esperar o tick
  assert.equal(t.channel.packets.at(-1).axes.left_x, .3);
  t.advance(3);
  t.api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: .5 });
  t.api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: .9 });
  assert.equal(t.channel.packets.length, base + 1);           // dentro de 8 ms: agenda um único envio
  assert.equal(t.timers.filter(x => x.callback).length, 1);
  t.run(5);                                                    // completa os 8 ms
  assert.equal(t.channel.packets.length, base + 2);
  assert.equal(t.channel.packets.at(-1).axes.left_x, .9);     // só o último valor
  t.run(8);
  t.api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: 0 });
  assert.equal(t.channel.packets.at(-1).axes.left_x, 0);      // soltura sai logo
  const seqs = t.channel.packets.map(p => p.seq);
  assert.deepEqual(seqs, [...seqs].sort((a, b) => a - b));    // sequência crescente
  t.dispose();
});

test('MEL-0132: eixorapido cancela envio pendente ao encerrar e respeita congestionamento', () => {
  const t = transport(false, true);
  t.advance(100);
  t.api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: .2 });
  t.advance(2);
  t.api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: .4 });   // agendado
  t.dispose();
  const count = t.channel.packets.length;
  t.run(20);
  assert.equal(t.channel.packets.length, count);              // timer cancelado
  const c = transport(false, true);
  c.advance(100);
  c.channel.bufferedAmount = 5000;
  assert.equal(c.api.sendWebRtcControl('s', { type: 'axis', name: 'left_x', value: .8 }), false);
  assert.equal(c.timers.length, 0);                            // congestionado: nada é agendado
  c.dispose();
});
