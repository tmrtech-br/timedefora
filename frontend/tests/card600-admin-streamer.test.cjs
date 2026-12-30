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

function loadStreamersModule({ react, consolesResponse = { data: [], error: null, loading: false }, detailData = null, onPost, onPatch, search = '' }) {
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
        if (typeof p === 'string' && p.startsWith('/admin/streamers/')) {
          return { data: detailData, error: null, loading: false, reload: () => {}, refresh: async () => ({ ok: true }) };
        }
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
    './StreamerApplications': { default: 'StreamerApplications' },
    './StreamerSales': { default: 'StreamerSales' },
    'next/navigation': { useSearchParams: () => new URLSearchParams(search) },
    './RejectionReasons': { default: 'RejectionReasons' },
    './Streamers.module.css': { default: {} },
    '@/lib/streamerApplication': { AUDIENCES: [], labelOf: () => '', maskWhatsapp: (v) => v },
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
  let idIdx = 0;
  return {
    reset() { sIdx = 0; rIdx = 0; idIdx = 0; },
    react: {
      useId() { return `uid-${idIdx++}`; },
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

const BASE_STREAMER = {
  id: 's1', name: 'Fulana', platforms: ['twitch'], commission_bps: 1000, status: 'active',
  pix_key_type: null, pix_updated_at: null, destination_masked: null, contact: '', channel_url: '', notes: '',
  started_on: null, email: 'fulana@exemplo.com', user_id: null, owner_user_id: null, owner_authorized: false,
  access: 'none', linked_username: null, email_sent: false, email_sent_at: null, has_active_coupon: false,
  coupon_code: null, coupon_state: null, coupons_used: 0, coupons_available: 0, receivable_cents: 0,
  available_cents: 0, pending_cents: 0, blocked_cents: 0, held_cents: 0, paid_cents: 0,
};

test('Card 600: rótulos claros, sem código morto has_console (B1) e espaçamento padronizado no formulário', () => {
  const src = fs.readFileSync(path.join(root, 'frontend/src/components/admin/Streamers.tsx'), 'utf8');
  const css = fs.readFileSync(path.join(root, 'frontend/src/app/globals.css'), 'utf8');
  assert.doesNotMatch(src, /label="Conta de proprietário"/);
  assert.doesNotMatch(src, /label="É proprietário"/);
  assert.doesNotMatch(src, /' · é proprietário'/);
  assert.doesNotMatch(src, /has_console/, 'B1: remover código morto has_console não enviado pelo backend');
  assert.match(src, /Conta que já é dona de consoles \(antifraude\)/);
  assert.match(src, /Autorizar a cadastrar consoles/);
  assert.match(src, /className="stack streamer-form"/);
  assert.match(css, /\.streamer-form\b/);
  assert.match(css, /\.streamer-form\s+\.field-foot:has\(>\s*span:empty\):not\(:has\(\.counter\)\)/);
});

test('Card 600 (M1): escolher conta antifraude com console NÃO trava nem altera interruptor de outro streamer', async () => {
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

  let tree = render();
  let { ownerField, ownerSelect, authSwitch } = findOwnerControls(tree);
  assert.equal(ownerField?.props.label, 'Conta que já é dona de consoles (antifraude)');
  assert.equal(collectText(authSwitch?.props.label), 'Autorizar a cadastrar consoles');
  assert.equal(authSwitch?.props.checked, false);
  assert.equal(Boolean(authSwitch?.props.disabled), false);

  // Admin preenche dados de um streamer que NÃO é o dono do console e escolhe dono_ps5 só no antifraude.
  findFieldControl(tree, 'Nome').props.onChange({ target: { value: 'Streamer Diferente' } });
  findFieldControl(tree, 'E-mail').props.onChange({ target: { value: 'streamer@canal.com' } });
  findNode(tree, (n) => n.type === 'MultiSelect').props.onChange(['twitch']);
  ownerSelect.props.onChange({ target: { value: 'u-console' } });

  tree = render();
  ({ authSwitch } = findOwnerControls(tree));
  assert.equal(authSwitch.props.checked, false, 'conta antifraude não deve auto-marcar o interruptor');
  assert.equal(Boolean(authSwitch.props.disabled), false, 'conta antifraude de terceiros não deve travar o interruptor');
  assert.doesNotMatch(collectText(authSwitch.props.label), /já é proprietário/i);

  // Admin liga manualmente o interruptor e salva: mantém ligado na tela E salva owner_authorized: true.
  authSwitch.props.onChange(true);
  tree = render();
  assert.equal(findOwnerControls(tree).authSwitch.props.checked, true);
  assert.equal(Boolean(findOwnerControls(tree).authSwitch.props.disabled), false);
  await findNode(tree, (n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
  assert.equal(posts.length, 1);
  assert.equal(posts[0].body.owner_user_id, 'u-console');
  assert.equal(posts[0].body.owner_authorized, true);
});

test('Card 600 (M1 + B5): quando o e-mail do cadastro pertence a quem já tem console ativo, trava com "já é proprietário" e aria-describedby sem conceder permissão', async () => {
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

  let tree = render();
  // E-mail de conta só com chave Pix (sem console): não trava nem marca.
  findFieldControl(tree, 'E-mail').props.onChange({ target: { value: 'semconsole@exemplo.com' } });
  tree = render();
  assert.equal(findOwnerControls(tree).authSwitch.props.checked, false);
  assert.equal(Boolean(findOwnerControls(tree).authSwitch.props.disabled), false);

  // E-mail de conta com console órfão (owner_active: false): não trava nem marca.
  findFieldControl(tree, 'E-mail').props.onChange({ target: { value: 'exdono@exemplo.com' } });
  tree = render();
  assert.equal(findOwnerControls(tree).authSwitch.props.checked, false);
  assert.equal(Boolean(findOwnerControls(tree).authSwitch.props.disabled), false);

  // E-mail da conta que já tem console ativo (case-insensitive + espaços): trava marcado com "já é proprietário".
  findFieldControl(tree, 'E-mail').props.onChange({ target: { value: ' DONO@EXEMPLO.COM ' } });
  tree = render();
  let { authSwitch } = findOwnerControls(tree);
  assert.equal(authSwitch.props.checked, true);
  assert.equal(authSwitch.props.disabled, true);
  assert.match(collectText(authSwitch.props.label), /Autorizar a cadastrar consoles/);
  assert.match(collectText(authSwitch.props.label), /já é proprietário/i);
  assert.ok(authSwitch.props.describedBy, 'B5: interruptor travado deve referenciar aviso via describedBy');
  const noteNode = findNode(tree, (n) => n.type === 'p' && n.props.id === authSwitch.props.describedBy);
  assert.ok(noteNode && /já é proprietário/i.test(collectText(noteNode)), 'B5: parágrafo com o mesmo id do describedBy deve existir');

  // Salvar não envia owner_authorized: true.
  findFieldControl(tree, 'Nome').props.onChange({ target: { value: 'Dono Streamer' } });
  findNode(tree, (n) => n.type === 'MultiSelect').props.onChange(['youtube']);
  tree = render();
  await findNode(tree, (n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
  assert.equal(posts.length, 1);
  assert.notEqual(posts[0].body.owner_authorized, true);

  // Trocar e-mail para outra pessoa destrava e volta desmarcado (estado nunca foi auto-marcado).
  findFieldControl(tree, 'E-mail').props.onChange({ target: { value: 'novo@canal.com' } });
  tree = render();
  ({ authSwitch } = findOwnerControls(tree));
  assert.equal(authSwitch.props.checked, false);
  assert.equal(Boolean(authSwitch.props.disabled), false);
});

test('Card 600 (M1 + B6): edição usa conta vinculada (user_id), preserva valor salvo e destrava se o e-mail for trocado', async () => {
  // 1) Conta vinculada SEM console, mas antifraude COM console: admin pode autorizar ou revogar livremente.
  {
    const { react, reset } = makeReactStub();
    const patches = [];
    const mod = loadStreamersModule({
      react,
      consolesResponse: { data: CONSOLES, error: null, loading: false },
      onPatch: async (url, body) => { patches.push({ url, body }); return { id: 's1', ...body }; },
    });
    const linkedNoConsole = {
      ...BASE_STREAMER, user_id: 'u-streamer-normal', access: 'linked', linked_username: 'fulana_tv',
      owner_user_id: 'u-console', owner_authorized: true,
    };
    const render = () => {
      reset();
      return mod.StreamerForm({ editing: linkedNoConsole, accounts: ACCOUNTS, hasAccess: true, onSaved: () => {}, onClose: () => {} });
    };
    let tree = render();
    const { authSwitch } = findOwnerControls(tree);
    assert.equal(authSwitch.props.checked, true);
    assert.equal(Boolean(authSwitch.props.disabled), false, 'conta antifraude com console não pode impedir revogação de outro streamer vinculado');
    authSwitch.props.onChange(false);
    tree = render();
    await findNode(tree, (n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
    assert.equal(patches[0].body.owner_authorized, false);
  }

  // 2) Conta vinculada COM console e owner_authorized: false -> trava como "já é proprietário" e mantém false no PATCH;
  //    se o e-mail mudar (desfaz vínculo), destrava para o novo destinatário.
  {
    const { react, reset } = makeReactStub();
    const patches = [];
    const mod = loadStreamersModule({
      react,
      consolesResponse: { data: CONSOLES, error: null, loading: false },
      onPatch: async (url, body) => { patches.push({ url, body }); return { id: 's1', ...body }; },
    });
    const linkedOwnerFalse = {
      ...BASE_STREAMER, email: 'dono@exemplo.com', user_id: 'u-console', access: 'linked', linked_username: 'dono_ps5',
      owner_user_id: null, owner_authorized: false,
    };
    const render = () => {
      reset();
      return mod.StreamerForm({ editing: linkedOwnerFalse, accounts: ACCOUNTS, hasAccess: true, onSaved: () => {}, onClose: () => {} });
    };
    let tree = render();
    let { authSwitch } = findOwnerControls(tree);
    assert.equal(authSwitch.props.checked, true);
    assert.equal(authSwitch.props.disabled, true);
    await findNode(tree, (n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
    assert.equal(patches[0].body.owner_authorized, false);

    // Trocar e-mail desfaz vínculo no servidor: interruptor destrava e volta ao estado real (false).
    findFieldControl(tree, 'E-mail').props.onChange({ target: { value: 'outra@pessoa.com' } });
    tree = render();
    ({ authSwitch } = findOwnerControls(tree));
    assert.equal(authSwitch.props.checked, false);
    assert.equal(Boolean(authSwitch.props.disabled), false);
  }

  // 3) B6: Conta vinculada COM console e owner_authorized: true -> trava como "já é proprietário" e preserva true no PATCH.
  {
    const { react, reset } = makeReactStub();
    const patches = [];
    const mod = loadStreamersModule({
      react,
      consolesResponse: { data: CONSOLES, error: null, loading: false },
      onPatch: async (url, body) => { patches.push({ url, body }); return { id: 's1', ...body }; },
    });
    const linkedOwnerTrue = {
      ...BASE_STREAMER, email: 'dono@exemplo.com', user_id: 'u-console', access: 'linked', linked_username: 'dono_ps5',
      owner_user_id: 'u-console', owner_authorized: true,
    };
    const render = () => {
      reset();
      return mod.StreamerForm({ editing: linkedOwnerTrue, accounts: ACCOUNTS, hasAccess: true, onSaved: () => {}, onClose: () => {} });
    };
    const tree = render();
    const { authSwitch } = findOwnerControls(tree);
    assert.equal(authSwitch.props.checked, true);
    assert.equal(authSwitch.props.disabled, true);
    await findNode(tree, (n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
    assert.equal(patches[0].body.owner_authorized, true);
  }
});

test('Card 600 (M1): ficha (DetailModal) exibe "já é proprietário" quando conta vinculada tem console e "autorizado a cadastrar consoles" quando só tem autorização', () => {
  const detailBase = {
    ...BASE_STREAMER,
    pix_key: null,
    email_sent_by_username: null,
    coupons: [],
    redemptions: [],
    payouts: [],
    access: 'linked',
    linked_username: 'dono_ps5',
  };

  // Vinculado com console e owner_authorized: false -> ficha mostra "já é proprietário".
  {
    const { react, reset } = makeReactStub();
    const mod = loadStreamersModule({
      react,
      consolesResponse: { data: CONSOLES, error: null, loading: false },
      detailData: { ...detailBase, user_id: 'u-console', owner_authorized: false },
    });
    assert.equal(typeof mod.DetailModal, 'function', 'DetailModal deve ser exportado para testes');
    reset();
    const tree = mod.DetailModal({ id: 's1', version: 0, onChanged: () => {}, onCoupon: () => {}, onClose: () => {} });
    const text = collectText(tree);
    assert.match(text, /já é proprietário/);
    assert.doesNotMatch(text, /autorizado a cadastrar consoles/);
  }

  // Vinculado sem console e owner_authorized: true -> ficha mostra "autorizado a cadastrar consoles".
  {
    const { react, reset } = makeReactStub();
    const mod = loadStreamersModule({
      react,
      consolesResponse: { data: CONSOLES, error: null, loading: false },
      detailData: { ...detailBase, user_id: 'u-streamer-normal', owner_user_id: 'u-console', owner_authorized: true },
    });
    reset();
    const tree = mod.DetailModal({ id: 's1', version: 0, onChanged: () => {}, onCoupon: () => {}, onClose: () => {} });
    const text = collectText(tree);
    assert.match(text, /autorizado a cadastrar consoles/);
    assert.doesNotMatch(text, /já é proprietário/);
  }
});

test('Card 600: fallback seguro quando /admin/consoles falha (403)', () => {
  const { react, reset } = makeReactStub();
  const mod = loadStreamersModule({
    react,
    consolesResponse: { data: null, error: { status: 403, message: 'Sem permissão' }, loading: false },
  });
  const render = () => {
    reset();
    return mod.StreamerForm({ editing: null, accounts: ACCOUNTS, hasAccess: true, onSaved: () => {}, onClose: () => {} });
  };

  let tree = render();
  findFieldControl(tree, 'E-mail').props.onChange({ target: { value: 'dono@exemplo.com' } });
  tree = render();
  const { authSwitch } = findOwnerControls(tree);
  assert.equal(authSwitch.props.checked, false);
  assert.equal(Boolean(authSwitch.props.disabled), false);
});
