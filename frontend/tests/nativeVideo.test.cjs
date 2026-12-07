const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../src/components/ConsoleVideo.tsx'), 'utf8');
const tuning = {};
vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/lib/tuning.ts'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { exports: tuning });
function mount(enabled) {
  const effects = [], events = new Map(), windowEvents = new Map(), properties = new Map(), classes = new Set();
  const element = { videoWidth: 1920, videoHeight: 1080,
    style: { setProperty: (k,v) => properties.set(k,v), removeProperty: k => properties.delete(k) },
    classList: { add: c => classes.add(c), remove: c => classes.delete(c) },
    addEventListener: (k,v) => events.set(k,v), removeEventListener: k => events.delete(k) };
  const densityEvents = new Map();
  const window = { devicePixelRatio: 2,
    addEventListener: (k,v) => windowEvents.set(k,v), removeEventListener: k => windowEvents.delete(k),
    matchMedia: () => ({ addEventListener: (k,v) => densityEvents.set(k,v), removeEventListener: k => densityEvents.delete(k) }) };
  let refs = 0;
  const exports = {};
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText, {
    exports, window, require(name) {
      if (name === 'react') return { useRef: v => ({ current: refs++ === 0 ? element : v }),
        useEffect: fn => effects.push(fn), useState: v => [v, () => {}], useCallback: fn => fn };
      if (name === 'react/jsx-runtime') return { jsx: () => null, jsxs: () => null };
      if (name === '@/lib/tuning') return { ...tuning, currentTuning: () => ({ nativeVideo: enabled }) };
      return {};
    } });
  exports.default({});
  const cleanup = effects[0]();
  return { element, window, properties, classes, events, windowEvents, densityEvents, cleanup };
}
test('MEL-0078: desligado nao altera elemento nem registra listeners', () => {
  const m = mount(false);
  assert.equal(m.classes.size + m.properties.size + m.events.size + m.windowEvents.size, 0);
  assert.equal(m.cleanup, undefined);
});
test('MEL-0078: metadados, resolucao, DPR e limpeza do efeito', () => {
  const m = mount(true);
  assert.equal(m.properties.get('--native-video-width'), '960px');
  m.element.videoWidth = 1280;
  m.element.videoHeight = 720;
  m.events.get('resize')();
  assert.equal(m.properties.get('--native-video-height'), '360px');
  m.window.devicePixelRatio = 1;
  m.densityEvents.get('change')();
  assert.equal(m.properties.get('--native-video-width'), '1280px');
  m.element.videoWidth = 0;
  m.events.get('loadedmetadata')();
  assert.equal(m.properties.get('--native-video-width'), '0px');
  m.cleanup();
  assert.equal(m.classes.size + m.properties.size + m.events.size + m.windowEvents.size + m.densityEvents.size, 0);
});
test('MEL-0078: CSS mantem reducao, centralizacao e fundo preto', () => {
  const css = fs.readFileSync(path.join(__dirname, '../src/app/globals.css'), 'utf8');
  assert.match(css, /\.console-video video \{[^}]*object-fit: contain;[^}]*background: #000;/);
  assert.match(css, /video\.cv-native-video \{[^}]*inset: 0; margin: auto;[^}]*max-width: var\(--native-video-width\);[^}]*max-height: var\(--native-video-height\);/);
});
