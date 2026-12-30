'use strict';
// Card 612: o link do aviso leva à fila; o login no meio do caminho não pode perder a aba pedida.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load(relPath, mocks, globals = {}) {
  const src = fs.readFileSync(path.join(__dirname, '../src', relPath), 'utf8');
  const compiled = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const exports = {};
  vm.runInNewContext(compiled, { exports, require: (name) => mocks[name], encodeURIComponent, ...globals });
  return exports.default;
}

for (const [search, expected] of [
  ['?aba=candidaturas', '/entrar?proximo=%2Fadmin%2Fstreamers%3Faba%3Dcandidaturas'],
  ['', '/entrar?proximo=%2Fadmin%2Fstreamers'],
]) {
  test(`Card 612: sem sessão, o login volta para /admin/streamers${search}`, () => {
    const visited = [];
    const RequireAuth = load('components/RequireAuth.tsx', {
      react: { useEffect: (effect) => effect() },
      'react/jsx-runtime': require('react/jsx-runtime'),
      'next/navigation': { usePathname: () => '/admin/streamers', useRouter: () => ({ replace: (url) => visited.push(url) }) },
      './ui': { Loading: 'Loading' },
      '@/lib/auth': { useAuth: () => ({ me: null, loading: false }) },
    }, { window: { location: { search } } });
    RequireAuth({ children: null });
    assert.deepEqual(visited, [expected]);
  });
}
