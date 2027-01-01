'use strict';
// Card 685: "Ver candidatura" remonta Streamers mesmo com ?aba=candidaturas já na URL (troca a aba e recarrega).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function keyOf(section, search) {
  const src = fs.readFileSync(path.join(__dirname, '../src/app/admin/[section]/page.tsx'), 'utf8');
  const compiled = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const exports = {};
  const component = new Proxy({}, { get: (_, name) => (name === '__esModule' ? true : () => null) });
  const navigation = { useParams: () => ({ section }), useSearchParams: () => new URLSearchParams(search) };
  vm.runInNewContext(compiled, {
    exports,
    require: (name) => (name === 'next/navigation' ? navigation : name === 'react/jsx-runtime' ? require(name) : component),
  });
  return exports.default().key;
}

test('Card 685: aviso novo muda a chave de Streamers mesmo com a mesma aba', () => {
  const open = keyOf('streamers', 'aba=candidaturas');
  const first = keyOf('streamers', 'aba=candidaturas&aviso=1');
  assert.notEqual(first, open);
  assert.notEqual(keyOf('streamers', 'aba=candidaturas&aviso=2'), first);
});

test('Card 685: as outras seções não remontam quando o parâmetro muda', () => {
  assert.equal(keyOf('aprovacoes', 'aba=games'), keyOf('aprovacoes', 'console=1'));
});
