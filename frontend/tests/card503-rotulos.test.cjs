const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const root = path.join(__dirname, '..', '..');
const labels = fs.readFileSync(path.join(root, 'frontend', 'src', 'lib', 'adminLabels.ts'), 'utf8');

function loadAdminLabels() {
  const exports = {};
  const module = { exports };
  const out = ts.transpileModule(labels, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  vm.runInThisContext(`(function(exports, require, module) {\n${out}\n})`)(exports, () => {
    throw new Error('import inesperado');
  }, module);
  return module.exports;
}

test('A17: toda ação de auditoria gravada pela API tem rótulo em português', () => {
  const missing = new Set();
  const app = path.join(root, 'backend', 'app');
  for (const file of fs.readdirSync(app, { recursive: true }).map(String).filter((f) => f.endsWith('.py'))) {
    for (const [, action] of fs.readFileSync(path.join(app, file), 'utf8').matchAll(/audit_event\(\s*[a-z_]+,\s*'([a-z_]+\.[a-z_0-9.]*[a-z0-9])'/g)) {
      if (!labels.includes(`'${action}':`)) missing.add(action);
    }
  }
  assert.deepEqual([...missing], []);
});

test('A17: eventLabel traduz eventos de candidatura de streamer e mantém fallback', () => {
  const { eventLabel } = loadAdminLabels();
  assert.equal(eventLabel('streamer_application'), 'Nova candidatura de streamer');
  assert.equal(eventLabel('streamer_applications_digest'), 'Resumo diário de candidaturas de streamer');
  assert.equal(eventLabel('evento_desconhecido'), 'evento_desconhecido');
});
