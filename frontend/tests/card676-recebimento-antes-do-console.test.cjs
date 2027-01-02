const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const jsx = (type, props) => ({ type, props });
const runtime = { jsx, jsxs: jsx, Fragment: 'Fragment' };
const empty = new Proxy({ __esModule: true, default: 'Componente' }, { get: (obj, key) => obj[key] ?? key });
function load(file, imports, globals = {}) {
  const context = { exports: {}, ...globals, require: (name) => imports[name] ?? (name === 'react/jsx-runtime' ? runtime : empty) };
  const source = fs.readFileSync(path.join(__dirname, '../src/components/owner', file), 'utf8');
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true } }).outputText, context);
  return context.exports;
}
function nodes(tree) {
  if (Array.isArray(tree)) return tree.flatMap(nodes);
  if (!tree || typeof tree !== 'object') return [];
  return [tree, ...nodes(tree.props?.children)];
}
function text(tree) {
  if (Array.isArray(tree)) return tree.map(text).join('');
  if (tree === null || tree === undefined || typeof tree === 'boolean') return '';
  return typeof tree === 'object' ? text(tree.props?.children) : String(tree);
}
const react = { useEffect() {}, useId: () => 'id', useState: (v) => [typeof v === 'function' ? v() : v, () => {}] };

function gate(pix, stripe, extra = {}) {
  return load('PayoutGate.tsx', {
    react,
    './PayoutGate.module.css': { __esModule: true, default: {} },
    '@/lib/hooks': { useApi: (url) => ({ data: url === '/me/stripe-account' ? stripe : pix, loading: false, error: null, reload() {}, ...extra }) },
    '@/lib/useCooldown': {
      NOTICE_COOLDOWN_SECONDS: 5,
      useCooldown: () => 0,
      cooldownLabel: (label) => label,
      cooldownAnnouncement: () => '',
      COOLDOWN_LIVE_PROPS: { className: 'sr-only', role: 'status', 'aria-live': 'polite', 'aria-atomic': true },
    },
  });
}

test('676: só o que falta é listado; Stripe não habilitado não aparece', () => {
  const both = gate(null, { enabled: true, status: 'pending' }).usePayoutSetup();
  assert.deepEqual(Array.from(both.missing, (item) => item.name), ['Chave Pix', 'Cadastro no Stripe']);
  assert.equal(both.hint, 'Falta a chave Pix e o cadastro no Stripe.');
  assert.equal(both.ready, false);
  assert.deepEqual(Array.from(gate(null, { enabled: false }).usePayoutSetup().missing, (item) => item.name), ['Chave Pix']);
  const restricted = gate({ kind: 'pix' }, { enabled: true, status: 'restricted' }).usePayoutSetup();
  assert.deepEqual(Array.from(restricted.missing, (item) => [item.name, item.status]), [['Cadastro no Stripe', 'Pendente']]);
  assert.equal(gate({ kind: 'bank' }, { enabled: false }).usePayoutSetup().ready, false);
  assert.equal(gate({ kind: 'pix' }, { enabled: true, status: 'active' }).usePayoutSetup().ready, true);
  assert.equal(gate({ kind: 'pix' }, { enabled: false }, { loading: true }).usePayoutSetup().ready, false);
});

test('676: a janela fecha com Esc, é descrita pelo motivo e o "Entendi" confirma', () => {
  let accepted = 0;
  const { PayoutModal } = gate(null, { enabled: false });
  const tree = PayoutModal({ missing: [{ name: 'Chave Pix', status: 'Falta', text: 'x' }], onClose() {}, onAccept: () => { accepted++; } });
  assert.equal(tree.type, 'ModalShell');
  assert.equal(tree.props.allowEscape, true);
  assert.equal(nodes(tree).find((n) => n.type === 'p').props.id, tree.props.describedBy);
  assert.doesNotMatch(text(tree), /Stripe/);
  nodes(tree).find((n) => n.type === 'button').props.onClick();
  assert.equal(accepted, 1);
});

function list(payout, readOnly = false) {
  const location = { hash: '#cadastro' };
  const draft = { fields: { console: { name: 'Rascunho' } } };
  const { default: OwnerConsoles } = load('OwnerConsoles.tsx', {
    react,
    './PayoutGate': { usePayoutSetup: () => payout, PayoutModal: 'PayoutModal' },
    '@/lib/psnRemoval': { unusedPsnAccounts: () => [], deleteConsoleThenAccounts() {} },
    './registrationDraft': { readRegistrationDrafts: () => ({ 'draft-1': draft }) },
    './OwnerRegistration': { __esModule: true, default: 'OwnerRegistration', RegistrationSummary: 'RegistrationSummary' },
    '@/components/admin/common': { useAction: () => ({ run() {}, msg: null }), useDelete: () => ({ remove() {}, dialog: null }) },
  }, { window: { location } });
  const all = nodes(OwnerConsoles({ consoles: [], accounts: [], ownerId: 'o', reload() {}, reloadAccounts() {}, onSupport() {}, readOnly }));
  const button = (label) => all.find((n) => n.type === 'button' && text(n).trim().endsWith(label));
  return { all, location, novo: button('Novo cadastro'), continuar: button('Continuar cadastro'), modal: all.find((n) => n.type === 'PayoutModal') };
}

test('676: sem recebimento, a janela abre ao entrar e os dois botões ficam desabilitados', () => {
  const screen = list({ ready: false, loading: false, error: null, hint: 'Falta cadastrar a chave Pix.', missing: [] });
  assert.equal(screen.novo.props.disabled, true);
  assert.equal(screen.continuar.props.disabled, true);
  assert.ok(screen.modal);
  screen.modal.props.onAccept();
  assert.equal(screen.location.hash, 'recebimento');
});

test('676: enquanto consulta fica bloqueado sem janela; configurado libera; visão da equipe não abre janela', () => {
  const loading = list({ ready: false, loading: true, error: null, missing: [] });
  assert.equal(loading.novo.props.disabled, true);
  assert.equal(loading.modal, undefined);
  const ready = list({ ready: true, loading: false, error: null, missing: [] });
  assert.equal(ready.novo.props.disabled, false);
  assert.equal(ready.continuar.props.disabled, false);
  assert.equal(ready.modal, undefined);
  assert.equal(list({ ready: false, loading: false, error: null, missing: [] }, true).modal, undefined);
});
