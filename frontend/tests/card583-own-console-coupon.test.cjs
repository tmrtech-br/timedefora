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

function loadTsModule(relPath, mocks) {
  const src = fs.readFileSync(path.join(root, relPath), 'utf8');
  const compiled = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const mod = { exports: {} };
  const req = (spec) => {
    if (spec in mocks) return mocks[spec];
    throw new Error(`Unmocked import ${spec} in ${relPath}`);
  };
  vm.runInNewContext(compiled, { exports: mod.exports, module: mod, require: req, URLSearchParams, encodeURIComponent });
  return mod.exports;
}

function makeReactStub(initialStates = []) {
  const states = [...initialStates];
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

function renderConsoleCheckModal({ consolesState, busy = false, initialConsoleId = '', initialResult = null, onGet }) {
  const { react, reset } = makeReactStub([initialConsoleId, initialResult]);
  const mod = loadTsModule('frontend/src/components/admin/ConsoleCheckModal.tsx', {
    react,
    'react/jsx-runtime': jsxRuntime,
    '@/components/busy/Busy': { BusyButton: 'BusyButton' },
    '@/components/ui': { Alert: 'Alert', Field: 'Field', Modal: 'Modal' },
    '@/lib/api': { get: onGet ?? (async () => ({})) },
    '@/lib/hooks': { useApi: () => consolesState },
    './common': { useAction: () => ({ run: (fn) => fn(), msg: null, busy }) },
  });
  const Component = mod.default;
  return () => {
    reset();
    return Component({ title: 'Testar cupom FULANA10 em console', path: '/admin/coupons/c1/console-check', hint: 'Hint', onClose: () => {} });
  };
}

test('Card 583 (B3): Coupons renderizado exibe Testar em console so para cupom de parceria e abre ConsoleCheckModal', () => {
  const { react, reset } = makeReactStub();
  const partnerCoupon = {
    id: 'c1', code: 'PARCEIRO10', description: '', discount_type: 'percent', discount_value: 10,
    max_redemptions: null, per_user_limit: 1, min_minutes: null, game_id: null, valid_from: null,
    valid_until: null, active: true, used: 0, pending: 0, state: 'active', streamer_id: 's1', streamer_name: 'Fulana',
  };
  const regularCoupon = { ...partnerCoupon, id: 'c2', code: 'COMUM10', streamer_id: null, streamer_name: null };

  const mod = loadTsModule('frontend/src/components/admin/Coupons.tsx', {
    react,
    'react/jsx-runtime': jsxRuntime,
    '@/components/busy/Busy': { BusyButton: 'BusyButton' },
    '@/components/ui': { Field: 'Field', Modal: 'Modal', Switch: 'Switch' },
    '@/lib/api': { patch: async () => ({}), post: async () => ({}) },
    '@/lib/hooks': { useApi: () => ({ data: [partnerCoupon, regularCoupon], error: null, setData: () => {} }) },
    '@/lib/format': { dateTime: (x) => String(x ?? ''), moneyWithCents: (x) => String(x) },
    '@/lib/useSeesMoney': { useSeesMoney: () => true },
    './ConsoleCheckModal': { default: 'ConsoleCheckModal' },
    './DateTimeField': { default: 'DateTimeField', isLocalDateTime: () => true },
    './common': {
      DataTable: 'DataTable', DropdownActions: 'DropdownActions', NewRecord: 'NewRecord',
      fromLocalInput: (x) => x, nowLocalInput: () => '2026-12-27T12:00', toLocalInput: () => '',
      useAction: () => ({ run: (fn) => fn(), msg: null, busy: false, clear: () => {} }),
      useDelete: () => ({ dialog: null, remove: () => {} }),
    },
  });
  const Coupons = mod.default;
  const render = () => { reset(); return Coupons({ games: [] }); };

  const tree = render();
  let table = null;
  walk(tree, (n) => { if (n.type === 'DataTable') table = n; });
  assert.ok(table, 'DataTable deve ser renderizada');
  const actionsCol = table.props.cols[table.props.cols.length - 1][1];

  const partnerMenu = actionsCol(partnerCoupon);
  const regularMenu = actionsCol(regularCoupon);
  const checkAction = partnerMenu.props.actions.find((a) => a.id === 'check-console');
  assert.ok(checkAction && checkAction.label === 'Testar em console', 'cupom de parceria deve oferecer Testar em console');
  assert.equal(regularMenu.props.actions.some((a) => a.id === 'check-console'), false, 'cupom comum nao deve oferecer Testar em console');

  // Acionar Testar em console abre ConsoleCheckModal apontando para o cupom correto.
  checkAction.execute();
  let modal = null;
  walk(render(), (n) => { if (n.type === 'ConsoleCheckModal') modal = n; });
  assert.ok(modal, 'ConsoleCheckModal deve abrir ao acionar Testar em console');
  assert.equal(modal.props.path, '/admin/coupons/c1/console-check');
});

test('Card 583 (Baixa 8B): Streamers renderizado exibe matchNotice ao salvar e limpa ao ver, filtrar ou excluir', async () => {
  const { react, reset } = makeReactStub();
  const fulana = {
    id: 's1', name: 'Fulana', platforms: ['twitch'], commission_bps: 1000, status: 'active',
    pix_key_type: null, destination_masked: null, contact: '', channel_url: '', notes: '',
    started_on: null, email: 'dono@exemplo.com', owner_user_id: null, email_sent: false, email_sent_at: null,
    has_active_coupon: true, coupon_code: 'FULANA10', coupon_state: 'active', coupons_used: 0, coupons_available: null,
    receivable_cents: 0, available_cents: 0, pending_cents: 0, blocked_cents: 0, held_cents: 0, paid_cents: 0,
  };
  const listing = { items: [fulana], totals: { receivable_cents: 0, available_cents: 0, pending_cents: 0, blocked_cents: 0, held_cents: 0, paid_cents: 0, coupons_used: 0 } };
  const mod = loadTsModule('frontend/src/components/admin/Streamers.tsx', {
    react,
    'react/jsx-runtime': jsxRuntime,
    '@/components/DateFilter': { default: 'DateFilter' },
    '@/components/ui': { Alert: 'Alert', Field: 'Field', Modal: 'Modal' },
    '@/components/busy/Busy': { BusyButton: 'BusyButton' },
    '@/lib/api': { del: async () => ({ archived: false }), patch: async () => fulana, post: async () => fulana },
    '@/lib/hooks': {
      useApi: (p) => ({
        data: p.includes('owner-accounts') || p.includes('applications') ? [] : p.includes('review') ? [] : listing,
        error: null, reload: () => {},
      }),
    },
    '@/lib/format': { dateTime: (x) => String(x ?? ''), moneyWithCents: (x) => String(x) },
    '@/lib/pix': { maskPix: (t, v) => v, PIX_TYPES: {}, pixApiType: (t) => t, pixError: () => null, pixKeyValue: (t, v) => v, pixTypeFromApi: () => '' },
    './AdminHeader': { default: 'AdminHeader' },
    './ConsoleCheckModal': { default: 'ConsoleCheckModal' },
    './StreamerApplications': { default: 'StreamerApplications' },
    './StreamerSales': { default: 'StreamerSales' },
    'next/navigation': { useSearchParams: () => new URLSearchParams() },
    './RejectionReasons': { default: 'RejectionReasons' },
    './Streamers.module.css': { default: {} },
    '@/lib/streamerApplication': { AUDIENCES: [], labelOf: () => '', maskWhatsapp: (v) => v },
    './Coupons': { useNewCoupon: () => ({ form: () => null }) },
    './common': {
      DataTable: 'DataTable', DropdownActions: 'DropdownActions', MultiSelect: 'MultiSelect',
      need: () => {}, nowLocalInput: () => '2026-12-27T12:00',
      useAction: () => ({ run: (fn) => fn(), msg: null, busy: false }),
      useAsk: () => [async () => 'encerramento', null],
      useConfirm: () => [async () => true, null],
    },
  });
  const Streamers = mod.default;
  const render = () => { reset(); return Streamers(); };
  const findWarnAlerts = (tree) => {
    const out = [];
    walk(tree, (n) => { if (n.type === 'Alert' && n.props.kind === 'warn') out.push(collectText(n)); });
    return out;
  };
  const triggerSavedWithMatch = () => {
    let newBtn = null;
    walk(render(), (n) => { if (n.type === 'button' && collectText(n).includes('Cadastrar novo')) newBtn = n; });
    assert.ok(newBtn);
    newBtn.props.onClick();
    let formNode = null;
    walk(render(), (n) => { if (typeof n.type === 'function' && n.type.name === 'StreamerForm') formNode = n; });
    assert.ok(formNode, 'StreamerForm deve abrir');
    formNode.props.onSaved({ ...fulana, owner_match_labels: ['Chave Pix em comum'] }, false);
  };

  // 1) Salvar com coincidencia mostra matchNotice; abrir Ver limpa matchNotice.
  triggerSavedWithMatch();
  let tree = render();
  assert.ok(findWarnAlerts(tree).some((t) => t.includes('Chave Pix em comum')), 'matchNotice deve aparecer apos salvar');
  let table = null;
  walk(tree, (n) => { if (n.type === 'DataTable') table = n; });
  const rowActions = () => table.props.cols[table.props.cols.length - 1][1](fulana).props.actions;
  rowActions().find((a) => a.id === 'view').execute();
  assert.deepEqual(findWarnAlerts(render()), [], 'abrir ficha (Ver) deve limpar matchNotice');

  // 2) Excluir streamer tambem limpa matchNotice.
  triggerSavedWithMatch();
  tree = render();
  assert.equal(findWarnAlerts(tree).length, 1);
  walk(tree, (n) => { if (n.type === 'DataTable') table = n; });
  rowActions().find((a) => a.id === 'delete').execute();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  assert.deepEqual(findWarnAlerts(render()), [], 'excluir streamer deve limpar matchNotice');

  // 3) Trocar filtro de streamer tambem limpa matchNotice.
  triggerSavedWithMatch();
  tree = render();
  assert.equal(findWarnAlerts(tree).length, 1);
  let filterSelect = null;
  walk(tree, (n) => { if (!filterSelect && n.type === 'select') filterSelect = n; });
  assert.ok(filterSelect);
  filterSelect.props.onChange({ target: { value: 's1' } });
  assert.deepEqual(findWarnAlerts(render()), [], 'trocar filtro deve limpar matchNotice');
});

test('Card 583: permissionLabel traduz as duas novas rotas administrativas', () => {
  const { permissionLabel } = loadTsModule('frontend/src/lib/permissionsLabels.ts', {});
  assert.equal(permissionLabel('GET /admin/coupons/{cid}/console-check'), 'Testar cupom em console');
  assert.equal(permissionLabel('GET /admin/streamers/{sid}/console-check'), 'Testar streamer em console');
});

test('Card 583 (B6): ConsoleCheckModal mostra estado de carregamento e desabilita o select', () => {
  const render = renderConsoleCheckModal({ consolesState: { data: null, error: null, loading: true } });
  const tree = render();
  let selectNode = null;
  walk(tree, (n) => { if (n.type === 'select') selectNode = n; });
  assert.ok(selectNode, 'select deve existir');
  assert.equal(selectNode.props.disabled, true);
  assert.match(collectText(selectNode), /Carregando consoles/);
});

test('Card 583 (B5): ConsoleCheckModal trata 403 de /admin/consoles com mensagem clara', () => {
  const render = renderConsoleCheckModal({
    consolesState: { data: null, error: { status: 403, message: 'Você não tem permissão para esta ação.' }, loading: false },
  });
  const tree = render();
  const alerts = [];
  let selectNode = null;
  walk(tree, (n) => {
    if (n.type === 'Alert') alerts.push(n);
    if (n.type === 'select') selectNode = n;
  });
  assert.equal(selectNode.props.disabled, true);
  assert.ok(alerts.some((a) => /Consoles/.test(collectText(a)) && /permiss/i.test(collectText(a))),
    `esperava alerta claro de 403, veio: ${alerts.map(collectText).join(' | ')}`);
});

test('Card 583 (B4): ConsoleCheckModal desabilita select durante consulta e exibe console_code no resultado', () => {
  const consoles = [{ id: 'con1', code: 'PS5-01', name: 'PS5 Sala 1' }];
  const during = renderConsoleCheckModal({
    consolesState: { data: consoles, error: null, loading: false },
    busy: true,
    initialConsoleId: 'con1',
  });
  let selectDuring = null;
  walk(during(), (n) => { if (n.type === 'select') selectDuring = n; });
  assert.equal(selectDuring.props.disabled, true);

  const after = renderConsoleCheckModal({
    consolesState: { data: consoles, error: null, loading: false },
    busy: false,
    initialConsoleId: 'con1',
    initialResult: {
      console_code: 'PS5-01',
      console_name: 'PS5 Sala 1',
      blocked: false,
      subcode: null,
      detail: 'Sem bloqueio por coincidência de proprietário.',
    },
  });
  const alerts = [];
  walk(after(), (n) => { if (n.type === 'Alert') alerts.push(collectText(n)); });
  assert.ok(alerts.some((t) => t.includes('PS5-01') && t.includes('Sem bloqueio por coincidência de proprietário.')),
    `resultado deve mostrar console_code e detail B3, veio: ${alerts.join(' | ')}`);
});
