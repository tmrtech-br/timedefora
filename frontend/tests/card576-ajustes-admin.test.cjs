const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const root = path.join(__dirname, '..', '..');
const src = path.join(__dirname, '..', 'src');
const read = (file) => fs.readFileSync(path.join(src, file), 'utf8');

function loadTs(file) {
  const exports = {};
  const module = { exports };
  const out = ts.transpileModule(read(file), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  vm.runInThisContext(`(function(exports, require, module) {\n${out}\n})`)(exports, () => {
    throw new Error('import inesperado');
  }, module);
  return module.exports;
}

test('Card 576 (A17): todo método do registry tem rótulo em português via adapterMethodLabel', () => {
  const { adapterMethodLabel } = loadTs('lib/adminLabels.ts');
  assert.equal(typeof adapterMethodLabel, 'function');
  const registry = fs.readFileSync(path.join(root, 'backend', 'app', 'gamebridge', 'registry.py'), 'utf8');
  const methods = [...registry.matchAll(/'method':\s*'([a-z_]+)'/g)].map((m) => m[1]);
  assert.ok(methods.length >= 6);
  for (const method of methods) {
    const label = adapterMethodLabel(method);
    assert.notEqual(label, method, `método sem tradução: ${method}`);
    assert.ok(label.length > 0);
  }
  assert.equal(adapterMethodLabel(null), '—');
  assert.equal(adapterMethodLabel(''), '—');
});

test('Card 576 (A17): Params.tsx não expõe nome de tabela interno policy_documents', () => {
  assert.doesNotMatch(read('components/admin/Params.tsx'), /\bpolicy_documents\b/);
});

test('Card 576 (A28): regras de toque >= 44 px em admin.css cobrem celular deitado (844x390)', () => {
  const css = read('app/admin.css');
  const landscape = /@media\s*\(max-width:\s*760px\)\s*,\s*\(max-width:\s*960px\)\s+and\s+\(max-height:\s*480px\)/g;
  const matches = css.match(landscape) || [];
  assert.ok(matches.length >= 3, `esperado >= 3 blocos landscape em admin.css, encontrado ${matches.length}`);
  assert.match(css, /\(max-width:\s*960px\)\s+and\s+\(max-height:\s*480px\)\s*\{[^}]*\.admin-filters/);
  assert.match(css, /\(max-width:\s*960px\)\s+and\s+\(max-height:\s*480px\)\s*\{[^}]*\.viz-bar-link/);
  assert.match(css, /\(max-width:\s*960px\)\s+and\s+\(max-height:\s*480px\)\s*\{[^\r\n]*\.viz-segment button/);
  assert.match(css, /\(max-width:\s*960px\)\s+and\s+\(max-height:\s*480px\)\s*\{[^\r\n]*\.admin-navigation \.admin-nav a/);
});

test('Card 576 (R2/R3/R4): agenda sem quebra nas setas, busca de jogos sem contador 0/50 e repasses sem nowrap no tablet', () => {
  const globals = read('app/globals.css');
  assert.match(globals, /\.agenda-day-picker\s*\{[^}]*flex-wrap:\s*nowrap/);
  assert.match(globals, /\.games-filters\s+\.field-foot:not\(:has\(\.err\)\)\s*\{\s*display:\s*none;\s*\}/);

  const payoutsCss = read('components/admin/OwnerPayouts.module.css');
  assert.doesNotMatch(payoutsCss, /@media\s*\(min-width:\s*900px\)/);
  assert.match(payoutsCss, /@media\s*\(min-width:\s*1101px\)\s*\{[\s\S]*\.reviewTable/);
  assert.doesNotMatch(payoutsCss, /\.root\s*:global\(\.table td:nth-child\(2\)\)\s*\{\s*white-space:\s*nowrap;\s*font-variant-numeric/);
});
