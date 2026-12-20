const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load({ fetch, type = 'reload' }) {
  const exports = {};
  const stored = new Map();
  const sessionStorage = { setItem: (k, v) => stored.set(k, v), getItem: k => stored.get(k) || null, removeItem: k => stored.delete(k) };
  const source = fs.readFileSync(path.join(__dirname, '../src/lib/reconnect-diagnostics.ts'), 'utf8');
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, {
    exports, sessionStorage, fetch, console: { info() {} },
    performance: { getEntriesByType: () => [{ type }] },
    require: () => ({ csrfToken: () => 'csrf' }),
  });
  return exports;
}

test('registra causa da recarga uma vez e descarta marcador em navegação normal', () => {
  const a = load({ fetch: () => Promise.resolve() });
  a.markReload('chunk');
  assert.equal(a.reloadCause(), 'chunk');
  assert.equal(a.reloadCause(), 'manual_ou_desconhecida');
  const b = load({ fetch: () => Promise.resolve(), type: 'navigate' });
  b.markReload('page_error');
  assert.equal(b.reloadCause(), null);
});

test('falha síncrona do transporte não interrompe a reprodução', () => {
  const a = load({ fetch: () => { throw Error('offline'); } });
  assert.doesNotThrow(() => a.recordReconnectEvent('s', 'segredo', { event: 'falha', cause: 'conexao_falhou' }));
});
