const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

const stub = () => () => null;

function renderLanding(me) {
  const source = fs.readFileSync(path.join(__dirname, '../src/app/alugue-seu-console/page.tsx'), 'utf8');
  const code = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  const mocks = {
    'next/link': { __esModule: true, default: ({ href, children, ...rest }) => React.createElement('a', { href, ...rest }, children) },
    'lucide-react': new Proxy({}, { get: stub }),
    '@/components/ConsoleRentArt': { __esModule: true, default: () => null },
    '@/components/ui': { Alert: ({ children }) => React.createElement('div', { role: 'status' }, children) },
    '@/components/busy/Busy': { BusyButton: ({ children }) => React.createElement('button', null, children) },
    '@/lib/api': { ApiError: class extends Error {}, post: async () => ({}) },
    '@/lib/auth': {
      useAuth: () => ({ me }),
      isStaff: (user) => Boolean(user?.roles.some((role) => ['operator', 'admin', 'superadmin'].includes(role))),
    },
    '@/lib/features': { useFeatures: () => null },
  };
  const module = { exports: {} };
  vm.runInNewContext(code, { module, exports: module.exports, require: (name) => (name in mocks ? mocks[name] : require(name)) });
  return renderToStaticMarkup(React.createElement(module.exports.default));
}

const ALREADY = /Seu interesse já estava registrado\. Continue pela adesão no portal\./;
const registeredAt = '2026-12-30T12:00:00Z';

test('Card 675: quem já registrou interesse vê a adesão direto, sem precisar clicar', () => {
  const html = renderLanding({ roles: ['client'], owner_interest_at: registeredAt });
  // Os dois pontos de chamada da pagina (topo e rodape).
  assert.equal(html.match(/href="\/proprietario" class="rent-cta-btn">Começar a adesão agora/g)?.length, 2);
  assert.match(html, ALREADY);
  assert.doesNotMatch(html, /Tenho interesse <|<button/);
});

test('Card 675: sem interesse registrado continua "Tenho interesse"', () => {
  for (const owner_interest_at of [null, undefined]) {
    const html = renderLanding({ roles: ['client'], owner_interest_at });
    assert.match(html, /<button>Tenho interesse/);
    assert.doesNotMatch(html, /Começar a adesão agora/);
    assert.doesNotMatch(html, ALREADY);
  }
});

test('Card 675: proprietário, equipe e visitante não recebem o aviso de interesse', () => {
  const owner = renderLanding({ roles: ['client', 'owner'], owner_interest_at: registeredAt });
  assert.match(owner, /Abrir meu portal/);
  const staff = renderLanding({ roles: ['admin'], owner_interest_at: registeredAt });
  assert.match(staff, /Contas da equipe não participam/);
  const visitor = renderLanding(null);
  assert.match(visitor, /href="\/cadastrar\?alugar=1" class="rent-cta-btn">Tenho interesse/);
  for (const html of [owner, staff, visitor]) {
    assert.doesNotMatch(html, /Começar a adesão agora/);
    assert.doesNotMatch(html, ALREADY);
  }
});
