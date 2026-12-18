const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const vm = require('node:vm');
const code = ts.transpileModule(fs.readFileSync('src/lib/mobileFullscreen.ts', 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
const moduleExports = {};
vm.runInNewContext(code, { exports: moduleExports });
function target() {
  const listeners = new Map();
  return { addEventListener: (name, fn) => listeners.set(name, fn), removeEventListener: (name) => listeners.delete(name), emit: (name) => listeners.get(name)?.(), listeners };
}
test('saída nativa por Voltar sincroniza o modo cheio e remove ouvintes', () => {
  const doc = Object.assign(target(), { fullscreenElement: null });
  const viewport = target();
  const changes = [];
  const cleanup = moduleExports.observeMobileFullscreen(doc, viewport, value => changes.push(value));
  viewport.emit('resize');
  assert.deepEqual(changes, []);
  doc.fullscreenElement = {};
  doc.emit('fullscreenchange');
  doc.fullscreenElement = null;
  viewport.emit('resize');
  assert.deepEqual(changes, [true, false]);
  cleanup();
  assert.equal(doc.listeners.size, 0);
  assert.equal(viewport.listeners.size, 0);
});
test('modo próprio permanece ativo quando fullscreen nativo não está disponível', () => {
  const doc = Object.assign(target(), { fullscreenElement: null });
  const viewport = target();
  const changes = [];
  moduleExports.observeMobileFullscreen(doc, viewport, value => changes.push(value));
  doc.emit('fullscreenchange');
  viewport.emit('resize');
  assert.deepEqual(changes, []);
});

