// Card 667: renderiza as telas com hooks e sessão trocados (sem navegador).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

const SRC = path.join(__dirname, '../src');
const h = React.createElement;
const empty = () => null;
const ui = {
  Alert: ({ children }) => h('div', { className: 'alert' }, children),
  BlockError: () => h('div', null, 'erro'),
  Skeleton: () => h('div', { className: 'skeleton' }),
  Field: ({ children }) => h('div', null, children),
};

/** Compila o arquivo e o que ele importa de src; `stubs` substitui qualquer import. */
function load(file, stubs) {
  const cache = {};
  const compile = (rel) => {
    if (cache[rel]) return cache[rel];
    const exports = (cache[rel] = {});
    const code = ts.transpileModule(fs.readFileSync(path.join(SRC, rel), 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
    }).outputText;
    vm.runInNewContext(code, { exports, URL, URLSearchParams, require: (id) => {
      if (id in stubs) return stubs[id];
      if (id.endsWith('.module.css')) return { __esModule: true, default: new Proxy({}, { get: (_, key) => String(key) }) };
      if (id === 'next/link') return { __esModule: true, default: ({ children, ...props }) => h('a', props, children) };
      if (id === '@/components/ui' || id === './ui') return ui;
      if (id === '@/lib/streamerPortal.mjs') return require(path.join(SRC, 'lib/streamerPortal.mjs'));
      if (id.startsWith('@/') || id.startsWith('.')) {
        const base = id.startsWith('@/') ? id.slice(2) : path.posix.join(path.posix.dirname(rel), id);
        return compile(['.tsx', '.ts'].map((ext) => base + ext).find((name) => fs.existsSync(path.join(SRC, name))));
      }
      return require(id);
    } });
    return exports;
  };
  return compile(file);
}

const render = (component, props) => renderToStaticMarkup(h(component, props));
// Sessão como a API entrega hoje: sem o campo `is_streamer`.
const me = (roles) => ({ roles, email_verified: true });
const auth = (roles) => ({ useAuth: () => ({ me: me(roles) }), isStaff: () => false });
const linked = (accepted, extra = {}) => ({ linked: true, name: 'Maria', status: 'active', is_owner: true, owner_authorized: false,
  terms: { accepted_at: accepted ? '2026-12-01T00:00:00Z' : null }, ...extra });
const streamerAccess = (value, extra = {}) => ({ useStreamerAccess: () => ({ linked: value, data: value, loading: false, error: null, reload() {}, ...extra }),
  notifyStreamerAccessChanged() {} });
const programTerms = (data) => ({ __esModule: true, default: empty, useProgramTerms: () => ({ data, loading: false }),
  ProgramTermsState: empty });
const common = { '@/components/RestrictedRights': { __esModule: true, default: empty }, '@/components/AuthCard':
  { __esModule: true, default: ({ title, children }) => h('div', null, title, children) }, './AuthCard':
  { __esModule: true, default: ({ title, children }) => h('div', null, title, children) } };

const restricted = (props, { roles = ['client', 'owner'], access = linked(false) } = {}) => render(load('components/RestrictedPortal.tsx', {
  ...common, '@/lib/auth': auth(roles), '@/lib/useStreamerAccess': streamerAccess(access),
  '@/components/owner/OwnerEnrollment': programTerms({ is_owner: true, accepted_at: null }),
  '@/components/RoleTerm': { __esModule: true, default: empty },
}).default, props);

test('perfil duplo bloqueado tem os dois termos no menu mesmo sem o campo is_streamer na sessão', () => {
  const html = restricted({ portal: 'owner', href: '/proprietario/termos' });
  assert.match(html, /Termo do Streamer/);
  assert.match(html, /Termo do Proprietário/);
  assert.equal(html.match(/>aceitar</g).length, 2);
  assert.match(html, /<h1[^>]*>Meu portal/);
  assert.match(html, /aria-label="Cadastro \(bloqueado\)"/);
});

test('na tela de recebimentos o bloqueio não ganha o menu do portal', () => {
  assert.doesNotMatch(restricted({ portal: 'owner', href: '/proprietario/termos', menu: false }), /<nav/);
});

test('o proprietário espera a consulta de streamer antes de decidir a tela, sem o campo is_streamer', () => {
  const Page = load('app/proprietario/page.tsx', {
    ...common, '@/lib/auth': auth(['client', 'owner']), '@/lib/api': { get: async () => [], setViewOwner() {} },
    '@/lib/useStreamerAccess': streamerAccess(null, { loading: true, data: null }),
    '@/components/owner/OwnerEnrollment': programTerms({ is_owner: true, accepted_at: null }),
    '@/components/RequireAuth': { __esModule: true, default: ({ children }) => children },
    '@/components/OwnerInventory': { __esModule: true, default: empty },
    '@/components/RestrictedPortal': { __esModule: true, default: () => h('div', null, 'Acesso restrito') },
    '@/components/streamer/StreamerPortal': { __esModule: true, default: empty },
  }).default;
  const html = render(Page);
  assert.match(html, /skeleton/);
  assert.doesNotMatch(html, /Acesso restrito/);
});

test('portal do streamer avisa que falta o termo de proprietário em qualquer endereço', () => {
  const Portal = load('components/streamer/StreamerPortal.tsx', {
    '@/components/owner/OwnerEnrollment': programTerms({ is_owner: true, accepted_at: null }),
    '@/components/streamer/StreamerDashboard': { __esModule: true, default: empty },
    '@/components/RetainedValue': { __esModule: true, default: empty, RetainedBanner: empty, useRetained: () => null },
    '@/components/StripeOnboarding': { PayoutSetup: empty },
    '@/components/SupportPanel': { __esModule: true, default: empty },
    '@/components/RoleTerm': { __esModule: true, default: empty },
  }).default;
  const html = render(Portal, { access: linked(true), onReloadAccess() {} });
  assert.match(html, /Falta aceitar o Termo do Proprietário/);
  assert.match(html, />aceitar</);
});

const roleTerm = (role, api, { roles = ['client'], access = null } = {}) => render(load('components/RoleTerm.tsx', {
  ...common, '@/lib/auth': auth(roles), '@/lib/useStreamerAccess': streamerAccess(access),
  '@/lib/hooks': { useApi: () => ({ reload() {}, ...api }) },
  './PolicyPage': { policySections: () => ({ intro: ['Abertura'], sections: [] }), slug: (s) => s },
}).default, { role });

test('o termo usa o contêiner dos documentos legais, que é o que torna a impressão legível', () => {
  const old = (version, has_text) => ({ version, has_text, valid_from: '2026-10-01T00:00:00Z', valid_until: null, accepted_at: null, changes: [] });
  const html = roleTerm('owner', { data: { version: '3.0', title: 'Termo', body: 'x', valid_from: '2026-12-01T00:00:00Z', valid_until: null,
    accepted_at: '2026-12-02T00:00:00Z', changes: [], history: [old('2.0', true), old('1.0', false)] } });
  assert.match(html, /^<div class="legal term">/);
  assert.match(html, /Ver versões anteriores \(2\)/);
  assert.equal(html.match(/Ver o texto desta versão/g).length, 1);
  assert.match(html, /O texto desta versão não está guardado/);
});

test('na impressão o texto ocupa a folha, sem a coluna do menu', () => {
  const css = fs.readFileSync(path.join(SRC, 'components/RoleTerm.module.css'), 'utf8');
  assert.match(css.slice(css.indexOf('@media print')), /:global\(\.owner-portal\) \{ display: block !important; \}/);
});

test('acesso negado leva ao termo do outro papel que a pessoa tem', () => {
  const denied = { data: null, error: { code: 'role_terms_forbidden', status: 403 } };
  assert.match(roleTerm('owner', denied, { access: linked(true) }), /href="\/streamer\/termo"[^>]*>Ver o meu Termo do Streamer/);
  assert.match(roleTerm('streamer', denied, { roles: ['client', 'owner'] }), /href="\/proprietario\/termo"[^>]*>Ver o meu Termo do Proprietário/);
  assert.doesNotMatch(roleTerm('owner', denied), /Ver o meu/);
});

test('aba de termo de um papel que a pessoa não tem cai no resumo, sem tela em branco', async () => {
  const { shownTab, termMenuItems } = await import('../src/lib/streamerPortal.mjs');
  const items = termMenuItems({ streamer: true });
  assert.equal(shownTab('termo-proprietario', items, true), 'dashboard');
  assert.equal(shownTab('termo-streamer', items, false), 'termo-streamer');
  assert.equal(shownTab('retido', items, false), 'dashboard');
  assert.equal(shownTab('suporte', [], false), 'suporte');
});

test('link antigo de um termo de papel no histórico não abre versão de outro documento', () => {
  const History = load('components/PolicyHistory.tsx', {
    'next/navigation': { useSearchParams: () => new URLSearchParams('doc=owner_terms&versao=2.0') },
    '@/lib/hooks': { useApi: () => ({ data: null, error: null, reload() {} }) },
    './PolicyPage': { policySections: () => ({ intro: [], sections: [] }) },
  }).default;
  assert.match(render(History), /Histórico dos termos/);
});
