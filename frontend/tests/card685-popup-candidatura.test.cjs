'use strict';
// Card 685: o aviso de candidatura sai com o botão "Ver candidatura" apontando para a fila.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const jsxRuntime = require('react/jsx-runtime');
const { renderToStaticMarkup } = require('react-dom/server');

test('Card 685: aviso de candidatura mostra "Ver candidatura" com o link da fila', () => {
  const src = fs.readFileSync(path.join(__dirname, '../src/components/admin/AdminPopups.tsx'), 'utf8');
  const compiled = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const item = { id: 'streamer_application:1', kind: 'streamer_application', title: 'Nova candidatura de streamer',
    text: 'Aguardando análise.', link: '/admin/streamers?aba=candidaturas', at: '2027-01-01T12:00:00Z' };
  let states = 0;
  const mocks = {
    react: {
      useState: (initial) => [states++ === 0 ? { since: '', sticky: false, seen: [], queue: [item] } : initial, () => {}],
      useEffect: () => {},
      useCallback: (fn) => fn,
    },
    'react/jsx-runtime': jsxRuntime,
    'next/link': { __esModule: true, default: ({ children, href, className }) => jsxRuntime.jsx('a', { href, className, children }) },
    'lucide-react': { X: () => null },
    '@/components/Toaster': { useDialogOpen: () => false },
    '@/lib/api': { get: async () => null },
    './AdminPopups.module.css': { __esModule: true, default: {} },
  };
  const exports = {};
  vm.runInNewContext(compiled, { exports, require: (name) => mocks[name] });
  const html = renderToStaticMarkup(exports.default({ userId: 'u1' }));
  assert.match(html, /<a href="\/admin\/streamers\?aba=candidaturas"[^>]*>Ver candidatura<\/a>/);
  assert.match(html, /Nova candidatura de streamer/);
});
