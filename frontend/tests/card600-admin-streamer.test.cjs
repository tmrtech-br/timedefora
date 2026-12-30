const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const root = path.join(__dirname, '..', '..');

const jsx = (type, props) => ({ type, props: props ?? {} });
const jsxRuntime = { jsx, jsxs: jsx, Fragment: Symbol('Fragment') };

function walk(node, visit) {
  if (!node || typeof node !== 'object') return;
  if (Array.isArray(node)) {
    for (const child of node) walk(child, visit);
    return;
  }
  visit(node);
  if (node.props && 'children' in node.props) walk(node.props.children, visit);
}

function collectText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(' ');
  if (typeof node === 'object' && node.props && 'children' in node.props) return collectText(node.props.children);
  return '';
}

function loadStreamersModule({ react, consolesResponse = { data: [], error: null, loading: false }, onPost, onPatch }) {
  const relPath = 'frontend/src/components/admin/Streamers.tsx';
  const src = fs.readFileSync(path.join(root, relPath), 'utf8');
  const compiled = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const mod = { exports: {} };
  const mocks = {
    react,
    'react/jsx-runtime': jsxRuntime,
    '@/components/DateFilter': { default: 'DateFilter' },
    '@/components/ui': { Alert: 'Alert', Field: 'Field', Modal: 'Modal', Switch: 'Switch' },
    '@/components/busy/Busy': { BusyButton: 'BusyButton' },
    '@/lib/api': {
      ApiError: Error,
      del: async () => ({ ok: true }),
      post: onPost ?? (async (_url, body) => ({ id: 's-new', ...body })),
      patch: onPatch ?? (async (_url, body) => ({ id: 's-edit', ...body })),
    },
    '@/lib/hooks': {
      useApi: (p) => {
        if (p === '/admin/consoles') return consolesResponse;
        return { data: null, error: null, loading: false, reload: () => {}, refresh: async () => ({ ok: true }) };
      },
    },
    '@/lib/format': { dateTime: (x) => String(x ?? ''), moneyWithCents: (x) => String(x) },
    '@/lib/pix': {
      maskPix: (_t, v) => v,
      PIX_TYPES: { email: { label: 'E-mail', placeholder: 'nome@exemplo.com', mode: 'email' } },
      pixApiType: (t) => t,
      pixError: () => null,
      pixKeyValue: (_t, v) => v,
      pixTypeFromApi: (t) => t ?? '',
    },
    './AdminHeader': { default: 'AdminHeader' },
    './ConsoleCheckModal': { default: 'ConsoleCheckModal' },
    './Coupons': { useNewCoupon: () => ({ form: () => null }) },
    './common': {
      DataTable: 'DataTable',
      DropdownActions: 'DropdownActions',
      MultiSelect: 'MultiSelect',
      need: (ok, msg) => { if (!ok) throw new Error(msg); },
      nowLocalInput: () => '2026-12-30T10:00',
      useAction: () => ({ run: (fn) => fn(), msg: null, busy: false }),
      useAsk: () => [async () => null, null],
      useConfirm: () => [async () => true, null],
    },
  };
  const req = (spec) => {
    if (spec in mocks) return mocks[spec];
    throw new Error(`Unmocked import ${spec} in ${relPath}`);
  };
  vm.runInNewContext(compiled, { exports: mod.exports, module: mod, require: req, URLSearchParams, encodeURIComponent, Set });
  return mod.exports;
}

function makeReactStub() {
  const states = [];
  const refs = [];
  let sIdx = 0;
  let rIdx = 0;
  return {
    reset() { sIdx = 0; rIdx = 0; },
    react: {
      useState(init) {
        const i = sIdx++;
        if (!(i in states)) states[i] = typeof init === 'function' ? init() : init;
        return [states[i], (v) => { states[i] = typeof v === 'function' ? v(states[i]) : v; }];
      },
      useRef(init) {
        const i = rIdx++;
        if (!(i in refs)) refs[i] = { current: init };
        return refs[i];
      },
    },
  };
}

function findOwnerControls(tree) {
  let ownerField = null;
  let ownerSelect = null;
  let authSwitch = null;
  walk(tree, (n) => {
    if (n.type === 'Field' && typeof n.props.label === 'string' && /antifraude|proprietário/i.test(n.props.label)) {
      ownerField = n;
      walk(n.props.children, (child) => {
        if (!ownerSelect && child.type === 'select') ownerSelect = child;
      });
    }
    if (n.type === 'Switch') authSwitch = n;
  });
  return { ownerField, ownerSelect, authSwitch };
}

function findFieldControl(tree, label) {
  let control = null;
  walk(tree, (n) => {
    if (n.type === 'Field' && n.props.label === label) {
      walk(n.props.children, (child) => {
        if (!control && (child.type === 'input' || child.type === 'select' || child.type === 'textarea')) control = child;
      });
    }
  });
  return control;
}

function findNode(tree, pred) {
  let found = null;
  walk(tree, (n) => { if (!found && pred(n)) found = n; });
  return found;
}

const ACCOUNTS = [
  { id: 'u-console', username: 'dono_ps5', email: 'dono@exemplo.com' },
  { id: 'u-pix-only', username: 'sem_console', email: 'semconsole@exemplo.com' },
  { id: 'u-orphan', username: 'ex_dono', email: 'exdono@exemplo.com' },
];

const CONSOLES = [
  { id: 'c1', owner_user_id: 'u-console', owner_active: true },
  { id: 'c2', owner_user_id: 'u-orphan', owner_active: false },
];

test('Card 600: rótulos claros no cadastro de streamer e sem rótulos antigos ambíguos', () => {
  const src = fs.readFileSync(path.join(root, 'frontend/src/components/admin/Streamers.tsx'), 'utf8');
  assert.doesNotMatch(src, /label="Conta de proprietário"/);
  assert.doesNotMatch(src, /label="É proprietário"/);
  assert.match(src, /Conta que já é dona de consoles \(antifraude\)/);
  assert.match(src, /Autorizar a cadastrar consoles/);
  assert.doesNotMatch(src, /' · é proprietário'/);
});

test('Card 600: interruptor desmarcado por padrão, nunca auto-marca ao escolher conta sem console, e permite marcação manual', async () => {
  const { react, reset } = makeReactStub();
  const posts = [];
  const mod = loadStreamersModule({
    react,
    consolesResponse: { data: CONSOLES, error: null, loading: false },
    onPost: async (url, body) => { posts.push({ url, body }); return { id: 's-new', ...body }; },
  });
  assert.equal(typeof mod.StreamerForm, 'function', 'StreamerForm deve ser exportado para testes');
  const render = () => {
    reset();
    return mod.StreamerForm({ editing: null, accounts: ACCOUNTS, hasAccess: true, onSaved: () => {}, onClose: () => {} });
  };

  // Estado inicial: rótulos novos, interruptor desmarcado e destravado.
  let tree = render();
  let { ownerField, ownerSelect, authSwitch } = findOwnerControls(tree);
  assert.equal(ownerField?.props.label, 'Conta que já é dona de consoles (antifraude)');
  assert.match(String(ownerField?.props.hint ?? ''), /antifraude/i);
  assert.equal(collectText(authSwitch?.props.label), 'Autorizar a cadastrar consoles');
  assert.equal(authSwitch?.props.checked, false);
  assert.equal(Boolean(authSwitch?.props.disabled), false);

  // Selecionar conta sem console (só chave Pix) NÃO auto-marca nem trava o interruptor.
  ownerSelect.props.onChange({ target: { value: 'u-pix-only' } });
  tree = render();
  ({ authSwitch } = findOwnerControls(tree));
  assert.equal(authSwitch.props.checked, false);
  assert.equal(Boolean(authSwitch.props.disabled), false);
  assert.doesNotMatch(collectText(authSwitch.props.label), /já é proprietário/i);

  // Selecionar conta com console órfão (owner_active: false) NÃO trava como "já é proprietário".
  findOwnerControls(tree).ownerSelect.props.onChange({ target: { value: 'u-orphan' } });
  tree = render();
  ({ authSwitch } = findOwnerControls(tree));
  assert.equal(authSwitch.props.checked, false);
  assert.equal(Boolean(authSwitch.props.disabled), false);

  // Preenche campos obrigatórios e salva sem ligar o interruptor: não envia owner_authorized: true.
  findFieldControl(tree, 'Nome').props.onChange({ target: { value: 'Streamer Sem Console' } });
  findNode(tree, (n) => n.type === 'MultiSelect').props.onChange(['twitch']);
  tree = render();
  await findNode(tree, (n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
  assert.equal(posts.length, 1);
  assert.equal(posts[0].body.owner_user_id, 'u-orphan');
  assert.notEqual(posts[0].body.owner_authorized, true);

  // Marcação manual explícita pelo admin envia owner_authorized: true.
  findOwnerControls(render()).authSwitch.props.onChange(true);
  tree = render();
  assert.equal(findOwnerControls(tree).authSwitch.props.checked, true);
  await findNode(tree, (n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
  assert.equal(posts.length, 2);
  assert.equal(posts[1].body.owner_authorized, true);
});

test('Card 600: conta escolhida que já tem console mostra interruptor marcado e travado com "já é proprietário" sem conceder permissão no envio', async () => {
  const { react, reset } = makeReactStub();
  const posts = [];
  const mod = loadStreamersModule({
    react,
    consolesResponse: { data: CONSOLES, error: null, loading: false },
    onPost: async (url, body) => { posts.push({ url, body }); return { id: 's-new', ...body }; },
  });
  const render = () => {
    reset();
    return mod.StreamerForm({ editing: null, accounts: ACCOUNTS, hasAccess: true, onSaved: () => {}, onClose: () => {} });
  };

  // Escolhe conta que já possui console ativo.
  let tree = render();
  findOwnerControls(tree).ownerSelect.props.onChange({ target: { value: 'u-console' } });
  tree = render();
  let { authSwitch } = findOwnerControls(tree);
  assert.equal(authSwitch.props.checked, true);
  assert.equal(authSwitch.props.disabled, true);
  assert.match(collectText(authSwitch.props.label), /Autorizar a cadastrar consoles/);
  assert.match(collectText(authSwitch.props.label), /já é proprietário/i);

  // Salvar cadastro novo com conta que já tem console NÃO envia owner_authorized: true.
  findFieldControl(tree, 'Nome').props.onChange({ target: { value: 'Streamer Dono' } });
  findNode(tree, (n) => n.type === 'MultiSelect').props.onChange(['youtube']);
  tree = render();
  await findNode(tree, (n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
  assert.equal(posts.length, 1);
  assert.equal(posts[0].body.owner_user_id, 'u-console');
  assert.notEqual(posts[0].body.owner_authorized, true);

  // Ao trocar a conta de volta para nenhuma, o interruptor destrava e volta DESMARCADO (nunca foi auto-marcado).
  findOwnerControls(tree).ownerSelect.props.onChange({ target: { value: '' } });
  tree = render();
  ({ authSwitch } = findOwnerControls(tree));
  assert.equal(authSwitch.props.checked, false);
  assert.equal(Boolean(authSwitch.props.disabled), false);
  assert.doesNotMatch(collectText(authSwitch.props.label), /já é proprietário/i);

  // Mesmo se o admin marcar o interruptor antes e depois escolher conta que já tem console, o envio não concede owner_authorized.
  authSwitch.props.onChange(true);
  tree = render();
  assert.equal(findOwnerControls(tree).authSwitch.props.checked, true);
  findOwnerControls(tree).ownerSelect.props.onChange({ target: { value: 'u-console' } });
  tree = render();
  assert.equal(findOwnerControls(tree).authSwitch.props.checked, true);
  assert.equal(findOwnerControls(tree).authSwitch.props.disabled, true);
  await findNode(tree, (n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
  assert.equal(posts.length, 2);
  assert.equal(posts[1].body.owner_user_id, 'u-console');
  assert.notEqual(posts[1].body.owner_authorized, true);
});

test('Card 600: fallback seguro quando /admin/consoles falha (403) e suporte a has_console na conta', () => {
  const { react, reset } = makeReactStub();
  const mod = loadStreamersModule({
    react,
    consolesResponse: { data: null, error: { status: 403, message: 'Sem permissão' }, loading: false },
  });
  const accountsWithFlag = [
    { id: 'u1', username: 'com_flag', email: 'a@exemplo.com', has_console: true },
    { id: 'u2', username: 'sem_flag', email: 'b@exemplo.com' },
  ];
  const render = () => {
    reset();
    return mod.StreamerForm({ editing: null, accounts: accountsWithFlag, hasAccess: true, onSaved: () => {}, onClose: () => {} });
  };

  // Sem consoles (403) e sem has_console: fica desmarcado e destravado (sem quebrar nem exibir erro).
  let tree = render();
  findOwnerControls(tree).ownerSelect.props.onChange({ target: { value: 'u2' } });
  tree = render();
  let { authSwitch } = findOwnerControls(tree);
  assert.equal(authSwitch.props.checked, false);
  assert.equal(Boolean(authSwitch.props.disabled), false);

  // Com has_console: true direto na conta: marca e trava com "já é proprietário".
  findOwnerControls(tree).ownerSelect.props.onChange({ target: { value: 'u1' } });
  tree = render();
  ({ authSwitch } = findOwnerControls(tree));
  assert.equal(authSwitch.props.checked, true);
  assert.equal(authSwitch.props.disabled, true);
  assert.match(collectText(authSwitch.props.label), /já é proprietário/i);
});

test('Card 600: editar streamer já vinculado a conta com console mantém owner_authorized original sem auto-conceder', async () => {
  const { react, reset } = makeReactStub();
  const patches = [];
  const mod = loadStreamersModule({
    react,
    consolesResponse: { data: CONSOLES, error: null, loading: false },
    onPatch: async (url, body) => { patches.push({ url, body }); return { id: 's1', ...body }; },
  });
  const existing = {
    id: 's1', name: 'Fulana', platforms: ['twitch'], commission_bps: 1000, status: 'active',
    pix_key_type: null, pix_updated_at: null, destination_masked: null, contact: '', channel_url: '', notes: '',
    started_on: null, email: 'fulana@exemplo.com', owner_user_id: 'u-console', owner_authorized: false,
    access: 'linked', email_sent: false, email_sent_at: null, has_active_coupon: false, coupon_code: null,
    coupon_state: null, coupons_used: 0, coupons_available: 0, receivable_cents: 0, available_cents: 0,
    pending_cents: 0, blocked_cents: 0, held_cents: 0, paid_cents: 0,
  };
  const render = () => {
    reset();
    return mod.StreamerForm({ editing: existing, accounts: ACCOUNTS, hasAccess: true, onSaved: () => {}, onClose: () => {} });
  };

  const tree = render();
  const { authSwitch } = findOwnerControls(tree);
  assert.equal(authSwitch.props.checked, true);
  assert.equal(authSwitch.props.disabled, true);
  assert.match(collectText(authSwitch.props.label), /já é proprietário/i);

  await findNode(tree, (n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
  assert.equal(patches.length, 1);
  assert.equal(patches[0].body.owner_authorized, false);
});
