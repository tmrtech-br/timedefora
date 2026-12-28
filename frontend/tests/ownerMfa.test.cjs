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
const auth = load('lib/auth.tsx', { 'next/navigation': {}, './api': {} });

test('MFA permite owner e staff sem promover owner a staff', () => {
  for (const role of ['owner', 'operator', 'admin', 'superadmin', 'client']) {
    const me = { roles: [role] };
    assert.equal(auth.canManageMfa(me), role !== 'client');
    assert.equal(auth.isStaff(me), !['owner', 'client'].includes(role));
  }
  assert.equal(auth.canManageMfa(null), false);
  assert.equal(auth.safeNextPath('//externo.invalid'), '/');
});

test('página MFA oferece ativação e confirmação ao proprietário e mantém staff', () => {
  for (const role of ['owner', 'operator', 'admin', 'superadmin']) {
    for (const enabled of [false, true]) {
      const component = (props) => React.createElement('div', null, props.subtitle, props.children);
      const mocks = {
        'next/navigation': { useRouter: () => ({}), useSearchParams: () => new URLSearchParams('proximo=/proprietario') },
        '@/lib/auth': { ...auth, useAuth: () => ({ me: { roles: [role], mfa_enabled: enabled }, loading: false }) },
        '@/lib/api': {},
      };
      for (const name of ['AuthCard', 'CodeField', 'DigitCodeField', 'QrCode']) mocks['@/components/' + name] = { default: component };
      mocks['@/components/busy/Busy'] = { BusyButton: ({ busy, busyLabel, children, ...props }) => React.createElement('button', props, children) };
      mocks['@/components/mfa/MfaForm'] = load('components/mfa/MfaForm.tsx', mocks);
      const page = load('app/mfa/page.tsx', mocks).default;
      const html = renderToStaticMarkup(React.createElement(page));
      assert.match(html, /conta Time de Fora/);
      assert.equal(html.includes('Ativar autenticação em dois fatores'), !enabled);
      if (!enabled) {
        assert.match(html, /<button[^>]*>Ativar autenticação em dois fatores<\/button>/);
        assert.doesNotMatch(html, /<form|Usar código de recuperação/);
      }
      if (enabled) assert.match(html, /Usar código de recuperação/);
    }
  }
});

test('desativação avisa o proprietário sobre novos vínculos e revogações do PlayStation App', () => {
  const component = (props) => React.createElement('div', null, props.children);
  for (const roles of [['owner'], ['client', 'owner'], ['operator'], ['client']]) {
    for (const enabled of [true, false]) {
      const mocks = {
        'next/link': { default: component },
        '@/lib/auth': { ...auth, useAuth: () => ({ me: { roles, mfa_enabled: enabled } }) },
        '@/lib/api': {}, '@/lib/hooks': { useApi: () => ({}) },
        '@/lib/device': {}, '@/lib/format': {},
        '@/components/admin/common': { useConfirm: () => [() => {}, null] },
        '@/components/Toaster': {}, './settings.module.css': { default: {} },
        '@/components/owner/OwnerActionRecovery': {},
        '@/components/busy/Busy': { BusyButton: 'button' },
        '@/components/busy/useActing': { useActing: () => ({ isActing: () => false, act: async () => {} }) },
      };
      for (const name of ['LimitedScroll', 'RequireAuth', 'DigitCodeField', 'QrCode']) {
        mocks['@/components/' + name] = { default: component };
      }
      mocks['@/components/ui'] = Object.fromEntries(
        ['Alert', 'BlockError', 'Empty', 'ErrorBox', 'Field', 'PageHeader', 'Skeleton'].map((name) => [name, component]));
      const page = load('app/configuracoes/page.tsx', mocks).default;
      const html = renderToStaticMarkup(React.createElement(page));
      const warning = 'Ao desativar, você não poderá criar novos vínculos nem revogar vínculos do PlayStation App';
      assert.equal(html.includes(warning), enabled && roles.includes('owner'));
      if (enabled && roles.includes('owner')) {
        assert.ok(html.indexOf(warning) < html.indexOf('>Desativar</button>'));
        assert.match(html, /Essas ações exigem autenticação em dois fatores ativa/);
      }
    }
  }
});

test('vínculo identifica o TOTP local e oferece retorno sem guardar credenciais', () => {
  class ApiError extends Error { constructor(code) { super(code); this.code = code; } }
  const wizard = load('components/PsAppLinkWizard.tsx', {
    'next/link': {}, 'next/navigation': {}, 'lucide-react': {},
    '@/components/DeviceArt': {}, '@/components/ui': {},
    '@/lib/api': { ApiError }, '@/components/Toaster': { toast() {} }, './PsAppLinkWizard.module.css': {},
    '@/components/owner/OwnerActionRecovery': {},
    '@/components/LinkVideoGuide': { default: () => null }, '@/components/useKeepOpen': {},
    '@/components/busy/Busy': { BusyOverlay: () => null },
    '@/components/busy/useActing': { useActing: () => ({ isActing: () => false, act: (_k, fn) => fn() }) },
  });
  for (const code of ['mfa_setup_required', 'mfa_required']) {
    assert.match(wizard.friendlyError(new ApiError(code)), /conta Time de Fora/);
  }
  const source = fs.readFileSync(path.join(__dirname, '../src/components/PsAppLinkWizard.tsx'), 'utf8');
  assert.match(source, /<OwnerActionRecovery code=\{recoveryCode\} onRecovered=/);
  assert.match(source, /code === 'mfa_required'\) \{\s*setPassword\(''\); setNpsso\(''\);/);
  assert.doesNotMatch(source, /href=\{`\/mfa/);
  assert.doesNotMatch(source, /(?:localStorage|sessionStorage)\.setItem/);
});

test('card 395: vínculo usa toast e explica erros conhecidos', () => {
  class ApiError extends Error { constructor(code, status = 409, data = {}) { super(code); this.code = code; this.status = status; this.data = data; } }
  const wizard = load('components/PsAppLinkWizard.tsx', {
    'next/link': {}, 'next/navigation': {}, 'lucide-react': {},
    '@/components/DeviceArt': {}, '@/components/ui': {},
    '@/lib/api': { ApiError }, '@/components/Toaster': { toast() {} }, './PsAppLinkWizard.module.css': {},
    '@/components/owner/OwnerActionRecovery': {},
    '@/components/LinkVideoGuide': { default: () => null }, '@/components/useKeepOpen': {},
    '@/components/busy/Busy': { BusyOverlay: () => null },
    '@/components/busy/useActing': { useActing: () => ({ isActing: () => false, act: (_k, fn) => fn() }) },
  });
  for (const code of ['psn_operation_pending', 'account_disabled', 'app_link_version', 'auth_required', 'forbidden']) {
    assert.notEqual(wizard.friendlyError(new ApiError(code)), 'Não foi possível concluir agora. Tente novamente.');
  }
  assert.equal(wizard.friendlyError(new ApiError('outro', 409, { detail: 'Mensagem do servidor.' })), 'Mensagem do servidor.');
  assert.equal(wizard.friendlyError(new ApiError('outro', 500, { detail: 'x' })), 'Não foi possível concluir agora. Tente novamente.');
  const source = fs.readFileSync(path.join(__dirname, '../src/components/PsAppLinkWizard.tsx'), 'utf8');
  assert.doesNotMatch(source, /<Alert inline/);
  assert.match(source, /toast\('ok'/);
  assert.doesNotMatch(source, /configuracoes/);
});
