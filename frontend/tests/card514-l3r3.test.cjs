const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');

const source = fs.readFileSync(path.join(__dirname, '..', 'src', 'lib', 'touch-prefs.ts'), 'utf8');
const mod = { exports: {} };
new Function('module', 'exports', 'require', ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText)(
  mod, mod.exports, () => ({}));
const { createDoubleTap } = mod.exports;

const tap = (t, at, distance = 0, duration = 60) => { t.down(at, distance); return t.up(at + duration); };

test('Card 514: só o segundo toque curto no centro, dentro da janela, conta como duplo', () => {
  let t = createDoubleTap();
  assert.equal(tap(t, 0), false);
  assert.equal(tap(t, 60 + 280), true);
  assert.equal(tap(t, 500), false, 'o terceiro toque começa outro par');
  t = createDoubleTap();
  tap(t, 0);
  assert.equal(tap(t, 60 + 281), false, 'lento');
  t = createDoubleTap();
  tap(t, 0, 0.41);
  assert.equal(tap(t, 100), false, 'fora do centro');
  t = createDoubleTap();
  tap(t, 0, 0, 221);
  assert.equal(tap(t, 250), false, 'toque longo');
});

test('Card 514: arrasto e reset descartam o primeiro toque', () => {
  const t = createDoubleTap();
  tap(t, 0);
  t.down(100, 0); t.move(0.9); t.move(0);
  assert.equal(t.up(150), false);
  assert.equal(tap(t, 200), false);
  t.cancel();
  assert.equal(tap(t, 300), false);
});
