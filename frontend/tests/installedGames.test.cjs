const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load(file, imports) {
  const context = { exports: {}, require: (name) => {
    if (name in imports) return imports[name];
    throw Error(`Import inesperado: ${name}`);
  } };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText, context);
  return context.exports;
}

const { inventoryNotice } = load('components/owner/InstalledGames.tsx', {
  react: { useEffect() {}, useState: (v) => [typeof v === 'function' ? v() : v, () => {}] },
  'react/jsx-runtime': { jsx() {}, jsxs() {}, Fragment: 1 },
  'lucide-react': {}, '@/components/TitleCombobox': { default: () => null }, '@/components/ui': {}, '@/lib/api': {}, '@/lib/format': {}, '@/components/admin/common': {},
});

const inv = (result, games = []) => ({ result, games, pending: [] });

test('sucesso com jogos não mostra aviso', () => {
  assert.equal(inventoryNotice(inv('success', [{ id: '1', title: 'GT7' }])), null);
});
test('sucesso sem nenhum jogo do catálogo avisa', () => {
  assert.match(inventoryNotice(inv('success')), /catálogo/);
});
test('vazio, indisponível, inválido e incompleto têm texto próprio e distinto', () => {
  const texts = ['empty', 'unavailable', 'invalid', 'incomplete'].map((r) => inventoryNotice(inv(r)));
  assert.equal(new Set(texts).size, 4);
  texts.forEach((t) => assert.ok(t && t.length > 10));
});
test('resultado desconhecido nunca fica sem aviso', () => {
  assert.ok(inventoryNotice(inv('xyz')));
});
