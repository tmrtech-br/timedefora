const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const jsx = (type, props) => ({ type, props });
const runtime = { jsx, jsxs: jsx, Fragment: 'Fragment' };
const ui = { Alert: 'Alert', ErrorBox: 'ErrorBox', Loading: 'Loading' };

function load(pix, stripe) {
  const context = { exports: {}, require: (name) => ({
    'react/jsx-runtime': runtime,
    '@/components/ui': ui,
    '@/lib/hooks': { useApi: (url) => ({ data: url === '/me/stripe-account' ? stripe : pix, loading: false, error: null, reload() {} }) },
  })[name] };
  const source = fs.readFileSync(path.join(__dirname, '../src/components/owner/PayoutGate.tsx'), 'utf8');
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText, context);
  return context.exports;
}
function text(tree) {
  if (Array.isArray(tree)) return tree.map(text).join('');
  if (tree === null || tree === undefined || typeof tree === 'boolean') return '';
  return typeof tree === 'object' ? text(tree.props?.children) : String(tree);
}
function hrefs(tree) {
  if (Array.isArray(tree)) return tree.flatMap(hrefs);
  if (!tree || typeof tree !== 'object') return [];
  return [...(tree.props?.href ? [tree.props.href] : []), ...hrefs(tree.props?.children)];
}
const form = 'FORMULARIO';

test('676: sem Pix e com Stripe habilitado, o formulário dá lugar à lista do que falta', () => {
  const { PayoutGate } = load(null, { enabled: true, status: 'pending' });
  const tree = PayoutGate({ children: form });
  assert.equal(tree.type, 'Alert');
  assert.match(text(tree), /Antes de cadastrar o console, configure seu recebimento/);
  assert.match(text(tree), /Pix: falta cadastrar/);
  assert.match(text(tree), /Stripe: falta concluir/);
  assert.doesNotMatch(text(tree), /FORMULARIO/);
  assert.deepEqual(hrefs(tree), ['#recebimento', '/recebimentos', '#recebimento']);
});

test('676: Stripe não habilitado não é listado; conta restrita aparece como pendente', () => {
  const off = load(null, { enabled: false, status: null }).PayoutGate({ children: form });
  assert.doesNotMatch(text(off), /Stripe/);
  const restricted = load({ kind: 'pix' }, { enabled: true, status: 'restricted' }).PayoutGate({ children: form });
  assert.match(text(restricted), /Pix: cadastrado/);
  assert.match(text(restricted), /Stripe: pendente/);
});

test('676: conta bancária legada não conta como Pix; tudo certo mostra o formulário e esconde o aviso', () => {
  assert.match(text(load({ kind: 'bank' }, { enabled: false }).PayoutGate({ children: form })), /Pix: falta cadastrar/);
  for (const stripe of [{ enabled: false }, { enabled: true, status: 'active' }]) {
    const { PayoutGate, PayoutNotice } = load({ kind: 'pix' }, stripe);
    assert.equal(text(PayoutGate({ children: form })), form);
    assert.equal(PayoutNotice(), null);
  }
  assert.match(text(load(null, { enabled: false }).PayoutNotice()), /configure seu recebimento/);
});
