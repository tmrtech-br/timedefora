const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

function load(file, mocks = {}) {
  const context = { exports: {}, require: (name) => name in mocks ? mocks[name]
    : name === '@/components/busy/Busy' ? { BusyOverlay: () => null, BusyButton: 'button' }
    : name === '@/components/busy/useActing' ? { useActing: () => ({ isActing: () => false, act: (_k, fn) => fn() }) }
    : require(name) };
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
    '@/components/LinkVideoGuide': { default: () => null }, '@/components/useKeepOpen': {},
    '@/components/busy/Busy': { BusyOverlay: () => null, BusyButton: 'button' },
    '@/lib/api': { ApiError }, '@/components/Toaster': { toast() {} }, './PsAppLinkWizard.module.css': {},
  });
  assert.equal(wizard.friendlyError(new ApiError('owner_terms_outdated')),
    'Aceite a versão vigente dos termos do proprietário para continuar');
});

test('botões de recuperação levam a termos e Configurações com retorno interno', () => {
  const { OwnerActionRecovery, ownerReturnPath } = load('components/owner/OwnerActionRecovery.tsx', {
    '@/components/mfa/MfaDialog': { default: () => null },
    '@/lib/auth': auth,
    'next/link': { default: ({ href, children, ...props }) => React.createElement('a', { href, ...props }, children) },
  });
  for (const bad of ['https://externo.invalid', '//externo.invalid', '/\\externo', '/proprietario?url=https://externo', '/proprietario/../admin', '/%2fexterno', null]) {
    assert.equal(ownerReturnPath(bad), '/proprietario');
  }
  for (const code of ['owner_terms_outdated', 'mfa_setup_required', 'mfa_required']) {
    const html = renderToStaticMarkup(React.createElement(OwnerActionRecovery, { code }));
    // Card 523: o segundo fator abre numa janela, sem link que tire a pessoa da tela.
    assert.match(html, code === 'owner_terms_outdated' ? /href="\/proprietario\/termos/ : /<button type="button"[^>]*>(Ativar|Confirmar) MFA<\/button>/);
    if (code !== 'owner_terms_outdated') assert.doesNotMatch(html, /href=/);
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
    '@/components/mfa/MfaDialog': { default: () => null },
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
  let nextLinks = 0;
  let cursor = 0;
  const hooks = { ...React, useEffect() {}, useState(initial) {
    const index = cursor++;
    if (!(index in values)) values[index] = initial;
    return [values[index], (value) => { values[index] = value; }];
  } };
  const { useAction } = load('components/admin/common.tsx', {
    'next/link': { default: ({ href, children, ...props }) => { nextLinks++; return React.createElement('a', { href, ...props }, children); } },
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
  assert.equal(nextLinks, 1);
});

function hookHarness() {
  const slots = [];
  let cursor = 0;
  return {
    react: { ...React, useEffect() {}, useRef(initial) {
      const index = cursor++;
      return slots[index] ||= { current: initial };
    }, useState(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial;
      return [slots[index], (value) => { slots[index] = typeof value === 'function' ? value(slots[index]) : value; }];
    } },
    render(Component, props) { cursor = 0; return Component(props); },
  };
}

function findElement(tree, predicate) {
  if (Array.isArray(tree)) return tree.map((child) => findElement(child, predicate)).find(Boolean);
  if (!tree || typeof tree !== 'object') return undefined;
  if (predicate(tree)) return tree;
  return findElement(tree.props?.children, predicate);
}

test('perfil preserva o erro de termos e oferece reaceite após POST negado', async () => {
  const harness = hookHarness();
  class ApiError extends Error { constructor() { super('Aceite a versão vigente dos termos do proprietário para continuar'); this.code = 'owner_terms_outdated'; } }
  const recovery = load('components/owner/OwnerActionRecovery.tsx', {
    '@/components/mfa/MfaDialog': { default: () => null },
    '@/lib/auth': auth, 'next/link': { default: ({ href, children }) => React.createElement('a', { href }, children) },
  });
  const profile = { display_name: 'Console', psn_online_id: 'Player', version: 1 };
  const Component = load('components/owner/OwnerConsoleProfile.tsx', {
    react: harness.react, '@/components/ui': { Alert: component, Field: component, Loading: component, FieldHelp: component },
    '@/components/ConsoleProfileStatus': { default: component },
    '@/lib/api': { ApiError, post: async () => { throw new ApiError(); } },
    '@/lib/hooks': { useApi: () => ({ data: { profile, version: 1, requirement_enabled: true } }) },
    '@/lib/consoleProfile': load('lib/consoleProfile.ts'), '@/components/consoleProfile.module.css': { default: {} },
    './OwnerActionRecovery': recovery,
    './ProfileTutorial': { default: () => null, ProfileLocked: () => null },
  }).default;
  const props = { console: { id: 'console', agent_id: 'agent' }, accounts: [{ id: 'account', status: 'linked', agent_id: 'agent' }] };
  let tree = harness.render(Component, props);
  findElement(tree, (el) => el.type === 'button' && el.props.children === 'Editar perfil').props.onClick();
  tree = harness.render(Component, props);
  await findElement(tree, (el) => el.type === 'form').props.onSubmit({ preventDefault() {} });
  const html = renderToStaticMarkup(harness.render(Component, props));
  assert.match(html, /Aceite a versão vigente/);
  assert.match(html, /href="\/proprietario\/termos"/);
  assert.doesNotMatch(html, /Confira o vínculo PSN/);
});

test('Cloud oferece reaceite em descoberta, gravação e remoção, preservando admin', async () => {
  for (const scope of ['owner', 'admin']) for (const action of ['discover', 'save', 'remove']) {
    const harness = hookHarness();
    class ApiError extends Error { constructor() { super('Aceite a versão vigente dos termos do proprietário para continuar'); this.code = 'owner_terms_outdated'; } }
    const recovery = load('components/owner/OwnerActionRecovery.tsx', {
    '@/components/mfa/MfaDialog': { default: () => null },
      '@/lib/auth': auth, 'next/link': { default: ({ href, children }) => React.createElement('a', { href }, children) },
    });
    const Component = load('components/Ps5CloudBinding.tsx', {
      react: harness.react,
      '@/components/ui': { Alert: component, Field: component, Modal: component, StatusPill: component, FieldHelp: component },
      '@/lib/api': { ApiError, safeErrorMessage: (error) => error.message,
        post: async () => { if (action === 'discover') throw new ApiError(); return { options: [{ option_id: 'option', name: 'PS5' }] }; },
        put: async () => { throw new ApiError(); }, del: async () => { throw new ApiError(); } },
      '@/lib/features': { useFeatures: () => ({ psapp_link_enabled: false }) },
      '@/lib/format': { dateTime: String },
      '@/lib/ps5Cloud': load('lib/ps5Cloud.ts'), '@/components/owner/OwnerActionRecovery': recovery,
    }).default;
    const props = { scope, consoleId: 'console', accountId: 'account', agentId: 'agent',
      summary: action === 'remove' ? { status: 'proposed' } : null, onChanged() {} };
    let tree = harness.render(Component, props);
    if (action === 'remove') {
      findElement(tree, (el) => el.type === 'button' && el.props.children === 'Remover vínculo Cloud').props.onClick();
      tree = harness.render(Component, props);
      findElement(tree, (el) => el.type === 'textarea').props.onChange({ target: { value: 'Motivo de teste' } });
      tree = harness.render(Component, props);
      findElement(tree, (el) => el.type === 'button' && el.props.children === 'Confirmar remoção').props.onClick();
    } else {
      findElement(tree, (el) => el.type === 'button' && el.props.children === 'Consultar PS5 no PlayStation App').props.onClick();
      await new Promise(setImmediate);
      if (action === 'save') {
        tree = harness.render(Component, props);
        findElement(tree, (el) => el.type === 'select').props.onChange({ target: { value: 'option' } });
        tree = harness.render(Component, props);
        findElement(tree, (el) => el.type === 'button' && el.props.children === 'Confirmar vínculo Cloud').props.onClick();
      }
    }
    await new Promise(setImmediate);
    tree = harness.render(Component, props);
    const errorTree = action === 'remove' ? findElement(tree, (el) => el.props?.title === 'Remover vínculo Cloud do PS5') : tree;
    const html = renderToStaticMarkup(errorTree);
    assert.match(html, /Aceite a versão vigente/);
    assert.equal(html.includes('href="/proprietario/termos"'), scope === 'owner');
  }
});

test('descoberta integrada oferece reaceite mesmo sem PS5 selecionado, em ambas as consultas', async () => {
  for (const denied of ['ps5-options', 'ps5-cloud-options']) {
    const harness = hookHarness();
    class ApiError extends Error { constructor() { super('Aceite a versão vigente dos termos do proprietário para continuar'); this.code = 'owner_terms_outdated'; } }
    const recovery = load('components/owner/OwnerActionRecovery.tsx', {
    '@/components/mfa/MfaDialog': { default: () => null },
      '@/lib/auth': auth, 'next/link': { default: ({ href, children }) => React.createElement('a', { href }, children) },
    });
    const Component = load('components/NativeConnection.tsx', {
      react: harness.react, '@/app/configuracoes/settings.module.css': { default: {} },
      '@/components/ui': { Alert: component, Field: component, Modal: component, FieldHelp: component },
      '@/components/VideoQualityPanel': { default: component },
      '@/lib/api': { ApiError, safeErrorMessage: (error) => error.message,
        post: async (path) => { if (path.endsWith('/' + denied)) throw new ApiError(); return { options: [] }; } },
      '@/lib/ps5Cloud': load('lib/ps5Cloud.ts'), '@/components/owner/OwnerActionRecovery': recovery,
    }).default;
    const props = { scope: 'owner', platform: 'PS5', consoleId: 'console', accountId: 'account',
      value: { agent_id: 'agent', network_route: 'internet_psn' }, set() {}, onSelect() {}, onSelectCloud() {} };
    const tree = harness.render(Component, props);
    findElement(tree, (el) => el.type === 'button' && [el.props.children].flat().includes(' Consultar consoles PS5')).props.onClick();
    await new Promise(setImmediate);
    const html = renderToStaticMarkup(harness.render(Component, props));
    assert.match(html, /Aceite a versão vigente/);
    assert.match(html, /href="\/proprietario\/termos"/);
  }
});
