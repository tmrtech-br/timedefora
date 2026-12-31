const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const context = { exports: {}, URL, require: (name) => (name === 'next/navigation' || name === './api' ? {} : require(name)) };
vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/lib/auth.tsx'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText, context);
const { safeNextPath } = context.exports;

test('mantém destinos internos, com query e hash', () => {
  for (const target of [
    '/', '/jogos', '/candidaturas?x=y', '/admin/parceiros?aba=candidaturas', '/streamer#recebimento',
    '/jogos/nome-do-jogo?a=1&b=2#topo', '/busca?q=%2f%2ftexto', '/busca?u=https://exemplo.invalid',
    '/arquivos/a%2fb', '/./ /', `/${'a'.repeat(10000)}`,
  ]) assert.equal(safeNextPath(target), target);
});

test('recusa destino que não é caminho interno', () => {
  for (const target of [
    '//host', '/..//host', '/.//host', '/a/..//host', '/%2e%2e//host', '/%2E//host', '/..//host?x=1#y',
    '/\\host', '/\\\\host', '\\\\host', '/a?x=\\', '/%2f%2fhost', '/%2F/host', '/%5chost', '/%5C%5Chost',
    '/./%2f%2fhost', '/\t/host', '/\n/host', '/a\u0000', '/a\u007f',
    'https://host', 'javascript:alert(1)', 'data:text/html,x', 'host', ' /jogos',
  ]) assert.equal(safeNextPath(target, '/proprietario'), '/', JSON.stringify(target));
});

test('usa o destino padrão quando não há caminho', () => {
  for (const empty of ['', null, undefined]) {
    assert.equal(safeNextPath(empty), '/');
    assert.equal(safeNextPath(empty, '/streamer'), '/streamer');
  }
});
