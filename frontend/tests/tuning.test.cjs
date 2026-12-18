const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const source = fs.readFileSync(path.join(__dirname, '../src/lib/tuning.ts'), 'utf8');
const context = { exports: {}, URLSearchParams, Promise };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: {
  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText, context);
const { readTuning, currentTuning, applyJitterTarget, lockPointer } = context.exports;

function store() {
  const data = new Map();
  return { getItem: k => data.get(k) ?? null, setItem: (k, v) => data.set(k, v), removeItem: k => data.delete(k) };
}
const plain = value => ({ ...value });

test('MEL-0062: mouse rápido padrão, off persistido e armazenamento indisponível', () => {
  const s = store();
  assert.equal(readTuning('', s).fastMouse, true);
  assert.equal(readTuning('?mouserapido=off', s).fastMouse, false);
  assert.equal(readTuning('', s).fastMouse, false);
  assert.equal(readTuning('?mouserapido=1', s).fastMouse, true);
  assert.equal(readTuning('', s).fastMouse, true);
  const unavailable = { getItem() { throw Error(); }, setItem() { throw Error(); } };
  for (const storage of [null, unavailable]) {
    assert.equal(readTuning('', storage).fastMouse, true);
    assert.equal(readTuning('?mouserapido=off', storage).fastMouse, false);
    assert.equal(readTuning('?mouserapido=1', storage).fastMouse, true);
  }
});

test('MEL-0062: atraso e mouse mantêm seus padrões e persistência', () => {
  const s = store();
  assert.deepEqual(plain(readTuning('', s)), { jitterMs: null, rawMouse: true, separateAudio: true, fastMouse: true, nativeVideo: false, fastAxes: false });
  assert.deepEqual(plain(readTuning('?atraso=40&mousedireto=1', s)), { jitterMs: 40, rawMouse: true, separateAudio: true, fastMouse: true, nativeVideo: false, fastAxes: false });
  assert.deepEqual(plain(readTuning('', s)), { jitterMs: 40, rawMouse: true, separateAudio: true, fastMouse: true, nativeVideo: false, fastAxes: false });
  assert.deepEqual(plain(readTuning('?atraso=off&mousedireto=off', s)), { jitterMs: null, rawMouse: false, separateAudio: true, fastMouse: true, nativeVideo: false, fastAxes: false });
  assert.equal(readTuning('?atraso=abc', s).jitterMs, null);
  assert.equal(readTuning('?atraso=9999', s).jitterMs, null);
});

test('MEL-0062: alvo do buffer só é aplicado quando ligado e suportado', () => {
  const receiver = { jitterBufferTarget: null };
  applyJitterTarget(receiver, null);
  assert.equal(receiver.jitterBufferTarget, null);
  applyJitterTarget(receiver, 40);
  assert.equal(receiver.jitterBufferTarget, 40);
  const old = {};
  applyJitterTarget(old, 40);
  assert.deepEqual(Object.keys(old), []);
});

test('MEL-0062: mouse direto volta ao modo comum sem suporte', async () => {
  const calls = [];
  const element = { requestPointerLock: options => {
    calls.push(options ? 'direto' : 'comum');
    if (options) { const e = new context.Promise((_, no) => no({ name: 'NotSupportedError' })); return e; }
  } };
  vm.runInContext('0', context);
  lockPointer(element, false);
  lockPointer(element, true);
  await new Promise(r => setTimeout(r, 10));
  assert.deepEqual(calls, ['comum', 'direto', 'comum']);
});

test('MEL-0062: separação A/V padrão, off persistido e reativação', () => {
  const s = store();
  assert.equal(readTuning('', s).separateAudio, true);
  s.setItem('lp_tuning_semsinc', '1');
  assert.equal(readTuning('', s).separateAudio, true);
  assert.equal(readTuning('?semsinc=off', s).separateAudio, false);
  assert.equal(s.getItem('lp_tuning_semsinc'), 'off');
  assert.equal(readTuning('', s).separateAudio, false);
  assert.equal(readTuning('?semsinc=1', s).separateAudio, true);
  assert.equal(s.getItem('lp_tuning_semsinc'), '1');
  assert.equal(readTuning('', s).separateAudio, true);
});

test('MEL-0062: sem armazenamento mantém padrão e respeita URL', () => {
  const blocked = {
    getItem() { throw new Error('blocked'); },
    setItem() { throw new Error('blocked'); },
    removeItem() { throw new Error('blocked'); },
  };
  for (const s of [null, blocked]) {
    assert.equal(readTuning('', s).separateAudio, true);
    assert.equal(readTuning('?semsinc=off', s).separateAudio, false);
    assert.equal(readTuning('?semsinc=1', s).separateAudio, true);
  }
});

test('MEL-0062: currentTuning seguro em SSR e navegação privada', () => {
  assert.deepEqual(plain(currentTuning()), { jitterMs: null, rawMouse: false, separateAudio: false, fastMouse: false, nativeVideo: false, fastAxes: false });
  context.window = {
    location: { search: '' },
    get localStorage() { throw new Error('blocked'); },
  };
  try {
    assert.equal(currentTuning().separateAudio, true);
    context.window.location.search = '?semsinc=off';
    assert.equal(currentTuning().separateAudio, false);
    context.window.location.search = '?semsinc=1';
    assert.equal(currentTuning().separateAudio, true);
  } finally {
    delete context.window;
  }
});


test('MEL-0062: mouse direto padrão, off persistido e reativação', () => {
  const s = store();
  assert.equal(readTuning('', s).rawMouse, true);
  assert.equal(readTuning('?mousedireto=off', s).rawMouse, false);
  assert.equal(s.getItem('lp_tuning_mousedireto'), 'off');
  assert.equal(readTuning('', s).rawMouse, false);
  assert.equal(readTuning('?mousedireto=1', s).rawMouse, true);
  assert.equal(s.getItem('lp_tuning_mousedireto'), '1');
  assert.equal(readTuning('', s).rawMouse, true);
  for (const value of ['0', 'true', '', '2']) {
    assert.equal(readTuning(`?mousedireto=${value}`, s).rawMouse, false);
    assert.equal(readTuning('', s).rawMouse, false);
  }
});

test('MEL-0062: mouse direto sem armazenamento respeita URL e padrão', () => {
  const blocked = {
    getItem() { throw Error('blocked'); },
    setItem() { throw Error('blocked'); },
    removeItem() { throw Error('blocked'); },
  };
  for (const s of [null, blocked]) {
    assert.equal(readTuning('', s).rawMouse, true);
    assert.equal(readTuning('?mousedireto=off', s).rawMouse, false);
    assert.equal(readTuning('?mousedireto=1', s).rawMouse, true);
  }
  context.window = {
    location: { search: '' },
    get localStorage() { throw Error('blocked'); },
  };
  try {
    assert.equal(currentTuning().rawMouse, true);
    context.window.location.search = '?mousedireto=off';
    assert.equal(currentTuning().rawMouse, false);
    context.window.location.search = '?mousedireto=1';
    assert.equal(currentTuning().rawMouse, true);
  } finally { delete context.window; }
});

test('MEL-0062: mouse direto aceita API antiga e fallback síncrono', () => {
  for (const throws of [false, true]) {
    const calls = [];
    const element = { requestPointerLock(options) {
      assert.equal(this, element);
      calls.push(options ? 'direto' : 'comum');
      if (options && throws) throw new TypeError('options unsupported');
    } };
    lockPointer(element, true);
    assert.deepEqual(calls, throws ? ['direto', 'comum'] : ['direto']);
  }
  assert.doesNotThrow(() => lockPointer(null, true));
  assert.doesNotThrow(() => lockPointer({}, true));
});


test('MEL-0078: tamanho nativo desligado, URL, persistencia e storage bloqueado', () => {
  const s = store();
  assert.equal(readTuning('', s).nativeVideo, false);
  assert.equal(readTuning('?videonativo=1', s).nativeVideo, true);
  assert.equal(readTuning('', s).nativeVideo, true);
  assert.equal(readTuning('?videonativo=off', s).nativeVideo, false);
  assert.equal(readTuning('', s).nativeVideo, false);
  assert.equal(readTuning('?videonativo=invalido', s).nativeVideo, false);
  for (const storage of [null, { getItem() { throw Error(); }, setItem() { throw Error(); } }]) {
    assert.equal(readTuning('', storage).nativeVideo, false);
    assert.equal(readTuning('?videonativo=1', storage).nativeVideo, true);
    assert.equal(readTuning('?videonativo=off', storage).nativeVideo, false);
  }
});

test('MEL-0078: limite em pixels fisicos, inclusive resolucao adaptativa e DPR invalido', () => {
  const size = context.exports.nativeVideoSize;
  assert.deepEqual(plain(size(1920, 1080, 1)), { maxWidth: '1920px', maxHeight: '1080px' });
  assert.deepEqual(plain(size(1920, 1080, 2)), { maxWidth: '960px', maxHeight: '540px' });
  assert.deepEqual(plain(size(1280, 720, 3)), { maxWidth: (1280/3)+'px', maxHeight: '240px' });
  for (const dpr of [0, -1, NaN, Infinity]) {
    assert.equal(size(640, 360, dpr).maxWidth, '640px');
  }
  assert.deepEqual(plain(size(0, 0, 2)), { maxWidth: '0px', maxHeight: '0px' });
});

test('MEL-0132: eixorapido desligado por padrão, ?eixorapido=1 liga e ?eixorapido=off desliga', () => {
  const data = new Map();
  const s = { getItem: k => data.get(k) ?? null, setItem: (k, v) => data.set(k, v), removeItem: k => data.delete(k) };
  assert.equal(readTuning('', s).fastAxes, false);
  assert.equal(readTuning('?eixorapido=1', s).fastAxes, true);
  assert.equal(readTuning('', s).fastAxes, true);
  assert.equal(readTuning('?eixorapido=off', s).fastAxes, false);
  assert.equal(readTuning('', s).fastAxes, false);
  assert.equal(readTuning('?eixorapido=invalido', s).fastAxes, false);
});

test('experimento Android: somente vídeo com flag explícita recebe dicas de baixa latência', () => {
  const android = 'Mozilla/5.0 (Linux; Android 14) Chrome/120';
  for (const [ua, query, kind, expected] of [
    [android, '?androidplayout=1', 'video', true], [android, '', 'video', false],
    [android, '?androidplayout=1', 'audio', false],
    ['Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Safari/605', '?androidplayout=1', 'video', false],
    ['Mozilla/5.0 (Windows NT 10.0) Chrome/120', '?androidplayout=1', 'video', false],
  ]) {
    const receiver = { jitterBufferTarget: 80, playoutDelayHint: 0.2 };
    applyJitterTarget(receiver, null, { userAgent: ua, search: query, kind });
    assert.equal(receiver.jitterBufferTarget, expected ? 0 : 80);
    assert.equal(receiver.playoutDelayHint, expected ? 0 : 0.2);
  }
  const unsupported = {};
  applyJitterTarget(unsupported, null, { userAgent: android, search: '?androidplayout=1', kind: 'video' });
  assert.deepEqual(unsupported, {});
  const rejected = { set jitterBufferTarget(_) { throw Error(); }, playoutDelayHint: 1 };
  assert.doesNotThrow(() => applyJitterTarget(rejected, null, { userAgent: android, search: '?androidplayout=1', kind: 'video' }));
  assert.equal(rejected.playoutDelayHint, 0);
});
