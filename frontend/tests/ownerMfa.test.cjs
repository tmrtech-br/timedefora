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
      const page = load('app/mfa/page.tsx', mocks).default;
      const html = renderToStaticMarkup(React.createElement(page));
      assert.match(html, /conta Time de Fora/);
      assert.equal(html.includes('Ativar autenticação em dois fatores'), !enabled);
      if (enabled) assert.match(html, /Usar código de recuperação/);
    }
  }
});

test('vínculo identifica o TOTP local e oferece retorno sem guardar credenciais', () => {
  class ApiError extends Error { constructor(code) { super(code); this.code = code; } }
  const wizard = load('components/PsAppLinkWizard.tsx', {
    'next/link': {}, 'next/navigation': {}, 'lucide-react': {},
    '@/components/DeviceArt': {}, '@/components/ui': {},
    '@/lib/api': { ApiError }, './PsAppLinkWizard.module.css': {},
  });
  for (const code of ['mfa_setup_required', 'mfa_required']) {
    assert.match(wizard.friendlyError(new ApiError(code)), /conta Time de Fora/);
  }
  const source = fs.readFileSync(path.join(__dirname, '../src/components/PsAppLinkWizard.tsx'), 'utf8');
  assert.match(source, /\/mfa\?proximo=\$\{encodeURIComponent\(pathname\)\}/);
  assert.match(source, /Ao voltar, abra o vínculo novamente/);
  assert.doesNotMatch(source, /(?:localStorage|sessionStorage)\.setItem/);
});
