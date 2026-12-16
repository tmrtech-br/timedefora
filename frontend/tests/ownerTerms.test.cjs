const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

function load(file, mocks = {}) {
  const context = { exports: {}, require: (name) => name in mocks ? mocks[name] : require(name) };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText, context);
  return context.exports;
}
const component = (props) => React.createElement('div', null, props.children);
const auth = load('lib/auth.tsx', { 'next/navigation': {}, './api': {} });

test('erro de termos do vínculo explica a recuperação', () => {
  class ApiError extends Error { constructor(code) { super(code); this.code = code; } }
  const wizard = load('components/PsAppLinkWizard.tsx', {
    'next/link': {}, 'next/navigation': {}, 'lucide-react': {},
    '@/components/DeviceArt': {}, '@/components/ui': {},
    '@/components/owner/OwnerActionRecovery': {},
    '@/lib/api': { ApiError }, './PsAppLinkWizard.module.css': {},
  });
  assert.equal(wizard.friendlyError(new ApiError('owner_terms_outdated')),
    'Aceite a versão vigente dos termos do proprietário para continuar');
});

test('botões de recuperação levam a termos e Configurações com retorno interno', () => {
  const { OwnerActionRecovery, ownerReturnPath } = load('components/owner/OwnerActionRecovery.tsx', {
    '@/lib/auth': auth,
    'next/link': { default: ({ href, children, ...props }) => React.createElement('a', { href, ...props }, children) },
  });
  for (const bad of ['https://externo.invalid', '//externo.invalid', '/\\externo', '/proprietario?url=https://externo', '/proprietario/../admin', '/%2fexterno', null]) {
    assert.equal(ownerReturnPath(bad), '/proprietario');
  }
  for (const code of ['owner_terms_outdated', 'mfa_setup_required', 'mfa_required']) {
    const html = renderToStaticMarkup(React.createElement(OwnerActionRecovery, { code }));
    assert.match(html, code === 'owner_terms_outdated' ? /href="\/proprietario\/termos/ : /href="\/configuracoes\?proximo=%2Fproprietario#mfa"/);
    assert.match(html, /class="btn/);
  }
  assert.equal(renderToStaticMarkup(React.createElement(OwnerActionRecovery, { code: 'forbidden' })), '');
});

test('reaceite reutiliza controles sem reinscrição', () => {
  const mocks = {
    'next/link': { default: component }, 'lucide-react': new Proxy({}, { get: () => component }),
    '@/components/ui': { Alert: component, Switch: ({ label }) => React.createElement('label', null, label) },
    '@/components/PasswordFields': { PasswordField: component },
    '@/components/PolicyPage': { policySections: () => ({ intro: [], sections: [{ title: 'Cláusula', paragraphs: ['Texto'] }] }) },
    '@/lib/api': {}, '@/lib/hooks': {}, '@/lib/auth': { useAuth: () => ({}) },
    './shared': { OWNER_RENTAL_ONLY_NOTICE: 'Uso exclusivo para aluguel' },
  };
  const Form = load('components/owner/OwnerEnrollment.tsx', mocks).default;
  const html = renderToStaticMarkup(React.createElement(Form, { reaccept: true, terms: {
    id: 'test', title: 'Termos', body: '', version: '2', is_owner: true, published_at: '2026-12-01',
  }, onDone: () => {} }));
  assert.match(html, /Aceitar versão vigente e continuar/);
  assert.match(html, /disabled=""/);
  assert.match(html, /Uso exclusivo para aluguel/);
  const source = fs.readFileSync(path.join(__dirname, '../src/components/owner/OwnerEnrollment.tsx'), 'utf8');
  assert.match(source, /reaccept \? '\/owner\/terms\/accept' : '\/owner\/self-enroll'/);
});

test('Configurações oferece confirmação ou retorno ao vínculo conforme o MFA', () => {
  const { SettingsMfaRecovery } = load('components/owner/OwnerActionRecovery.tsx', {
    '@/lib/auth': auth,
    'next/link': { default: ({ href, children }) => React.createElement('a', { href }, children) },
  });
  for (const enabled of [false, true]) for (const verified of [false, true]) {
    const html = renderToStaticMarkup(React.createElement(SettingsMfaRecovery, { enabled, verified }));
    if (!enabled) assert.match(html, /ative o autenticador abaixo/);
    else if (!verified) assert.match(html, /href="\/mfa\?proximo=%2Fproprietario"/);
    else assert.match(html, /href="\/proprietario"/);
  }
});

test('ações compartilhadas do portal mantêm erro de termos com botão de reaceite', async () => {
  const values = [];
  let cursor = 0;
  const hooks = { ...React, useEffect() {}, useState(initial) {
    const index = cursor++;
    if (!(index in values)) values[index] = initial;
    return [values[index], (value) => { values[index] = value; }];
  } };
  const { useAction } = load('components/admin/common.tsx', {
    react: hooks, '@/components/ui': { Alert: component },
    '@/lib/api': { safeErrorMessage: (error) => error.message }, '@/components/ResponsiveTable.module.css': {},
  });
  const error = Object.assign(new Error('Aceite a versão vigente dos termos do proprietário para continuar'), { code: 'owner_terms_outdated' });
  await useAction().run(async () => { throw error; });
  cursor = 0;
  const html = renderToStaticMarkup(useAction().msg);
  assert.match(html, /Aceite a versão vigente/);
  assert.match(html, /href="\/proprietario\/termos"/);
  assert.match(html, /Ler e aceitar termos/);
});
