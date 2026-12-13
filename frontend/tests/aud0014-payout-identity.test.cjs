const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');

function harness(hasPassword, failSave = false) {
  const source = fs.readFileSync(require('node:path').join(__dirname, '../src/components/OwnerInventory.tsx'), 'utf8');
  const states = [];
  let cursor = 0;
  let pending;
  let resets = 0;
  const calls = [];
  const jsx = (type, props) => ({ type, props });
  const react = { useState(value) { const i = cursor++; if (!(i in states)) states[i] = value; return [states[i], (v) => { states[i] = v; }]; }, useEffect() {} };
  const api = {
    ApiError: class extends Error {},
    async post(url) { calls.push(['POST', url]); },
    async put(url, body) { calls.push(['PUT', url, body]); if (failSave) throw new Error('recusado'); },
  };
  const context = {
    exports: {},
    FormData: class { constructor(form) { return Object.entries(form.values); } },
    require(name) {
      if (name === 'react') return react;
      if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx };
      if (name === '@/lib/auth') return { useAuth: () => ({ me: { has_password: hasPassword } }) };
      if (name === '@/lib/api') return api;
      if (name === '@/components/admin/common') return { useAction: () => ({ busy: false, msg: null, run(fn) { pending = Promise.resolve().then(fn).catch(() => {}); return pending; } }) };
      return {};
    },
  };
  vm.runInNewContext(ts.transpileModule(source + '\nexports.Form = PayoutForm;', { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText, context);
  const render = () => { cursor = 0; return context.exports.Form({ onSaved() {} }); };
  function nodes(tree, predicate) {
    if (!tree || typeof tree !== 'object') return [];
    if (Array.isArray(tree)) return tree.flatMap((n) => nodes(n, predicate));
    return [...(predicate(tree) ? [tree] : []), ...nodes(tree.props?.children, predicate)];
  }
  return { render, nodes, calls, wait: () => pending, resets: () => resets,
    async submit(tree, values) { tree.props.onSubmit({ preventDefault() {}, currentTarget: { values, reset() { resets++; } } }); await pending; } };
}

test('OAuth pede código por e-mail e o envia ao salvar; senha continua obrigatória para contas com senha', async () => {
  const h = harness(false);
  let tree = h.render();
  assert.equal(h.nodes(tree, (n) => n.props?.name === 'current_password').length, 0);
  const code = h.nodes(tree, (n) => n.props?.name === 'confirmation_code')[0];
  assert.ok(code?.props.required);
  const send = h.nodes(tree, (n) => n.type === 'button' && n.props.type === 'button')[0];
  assert.ok(send);
  send.props.onClick();
  await h.wait();
  assert.equal(h.calls[0][1], '/owner/payout-destination/confirmation');
  await h.submit(tree, { pix_key: '12345678909', confirmation_code: '12345678' });
  assert.equal(h.calls[1][2].confirmation_code, '12345678');
  assert.equal(h.calls[1][2].pix_key_type, 'cpf');
  assert.equal(h.resets(), 1);
  const pw = harness(true);
  tree = pw.render();
  assert.ok(pw.nodes(tree, (n) => n.props?.name === 'current_password')[0].props.required);
  assert.equal(pw.nodes(tree, (n) => n.props?.name === 'confirmation_code').length, 0);
});

test('falha preserva formulário e tipo telefone é enviado explicitamente', async () => {
  const h = harness(false, true);
  let tree = h.render();
  const selects = h.nodes(tree, (n) => n.type === 'select');
  selects[1].props.onChange({ target: { value: 'phone' } });
  tree = h.render();
  await h.submit(tree, { pix_key: '(11) 99999-8888', confirmation_code: '12345678' });
  assert.equal(h.calls[0][2].pix_key, '+5511999998888');
  assert.equal(h.calls[0][2].pix_key_type, 'phone');
  assert.equal(h.resets(), 0);
});
