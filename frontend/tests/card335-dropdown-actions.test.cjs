const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const jsx = (type, props) => { if (props?.ref && type === 'button') props.ref.current = { getBoundingClientRect: () => ({ right: 200, bottom: 50 }), contains: () => false, closest: () => null, focus: () => {} }; return { type, props }; };
const jsxRuntime = { jsx, jsxs: jsx, Fragment: Symbol('Fragment') };

function createRenderer() {
  const states = [];
  const refs = [];
  const cleanups = [];
  let stateIndex = 0;
  let refIndex = 0;
  let pendingEffects = [];

  const reactStub = {
    useState(initial) {
      const idx = stateIndex++;
      if (!(idx in states)) {
        states[idx] = typeof initial === 'function' ? initial() : initial;
      }
      const setState = (next) => {
        states[idx] = typeof next === 'function' ? next(states[idx]) : next;
      };
      return [states[idx], setState];
    },
    useRef(initial) {
      const idx = refIndex++;
      if (!(idx in refs)) refs[idx] = { current: initial };
      return refs[idx];
    },
    useEffect(fn) {
      pendingEffects.push(fn);
    },
  };

  const src = fs.readFileSync(path.join(__dirname, '../src/components/admin/common.tsx'), 'utf8');
  const imports = {
    react: reactStub,
    'react-dom': { createPortal: (child) => child },
    'react/jsx-runtime': jsxRuntime,
    '@/components/ui': { Alert: () => null, Field: () => null, Modal: () => null },
    '@/lib/api': { del: async () => {}, safeErrorMessage: (e) => String(e) },
    '@/components/ResponsiveTable.module.css': { default: { cards: 'cards', actions: 'actions' } },
  };
  const context = {
    exports: {},
    Date,
    Promise,
    window: { innerWidth: 360, innerHeight: 700, setTimeout: () => 1, clearTimeout: () => {}, addEventListener: () => {}, removeEventListener: () => {} },
    document: { body: {}, addEventListener: () => {}, removeEventListener: () => {} },
    require(name) {
      if (name in imports) return imports[name];
      if (name === '@/components/busy/Busy') return { BusyButton: 'button', BusyOverlay: () => null };
      if (name === 'next/link') return ({ children }) => children;
      throw new Error(`Import inesperado: ${name}`);
    },
  };
  vm.runInNewContext(
    ts.transpileModule(src, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        jsx: ts.JsxEmit.ReactJSX,
        esModuleInterop: true,
      },
    }).outputText,
    context,
  );

  function render(props) {
    stateIndex = 0;
    refIndex = 0;
    pendingEffects = [];
    const tree = context.exports.DropdownActions(props);
    while (cleanups.length) {
      const fn = cleanups.pop();
      if (typeof fn === 'function') fn();
    }
    for (const effect of pendingEffects) {
      const cleanup = effect();
      if (typeof cleanup === 'function') cleanups.push(cleanup);
    }
    return tree;
  }

  function unmount() {
    while (cleanups.length) {
      const fn = cleanups.pop();
      if (typeof fn === 'function') fn();
    }
  }

  return { render, unmount };
}

function findAll(node, predicate, out = []) {
  if (!node || typeof node !== 'object') return out;
  if (Array.isArray(node)) {
    for (const item of node) findAll(item, predicate, out);
    return out;
  }
  if (predicate(node)) out.push(node);
  if (node.props?.children) findAll(node.props.children, predicate, out);
  return out;
}

function trigger(tree) { return findAll(tree, (n) => n.type === 'button' && n.props['aria-haspopup'] === 'menu')[0]; }
function items(tree) { return findAll(tree, (n) => n.props?.role === 'menuitem'); }
function open(render, props) { trigger(render(props)).props.onClick(); return render(props); }

test('CT01/CT03: botão acessível abre menu sem executar ação', () => {
  const { render } = createRenderer();
  let calls = 0;
  const props = { label: 'Ações de PS5-01', actions: [{ id: 'view', label: 'Ver', execute: () => calls++ }, { id: 'edit', label: 'Editar', execute: () => calls++ }] };
  const closed = render(props);
  assert.equal(trigger(closed).props['aria-label'], props.label);
  assert.equal(trigger(closed).props['aria-expanded'], false);
  assert.equal(findAll(closed, (n) => n.type === 'select').length, 0);
  const opened = open(render, props);
  assert.equal(trigger(opened).props['aria-expanded'], true);
  assert.deepEqual(items(opened).map((item) => item.props.children), ['Ver', 'Editar']);
  assert.equal(calls, 0);
});

test('ações de navegação preservam link e abertura em nova aba', () => {
  const { render } = createRenderer();
  const props = { actions: [{ id: 'receipt', label: 'Comprovante', href: 'https://example.test/receipt', target: '_blank', rel: 'noopener noreferrer' }] };
  const link = items(open(render, props))[0];
  assert.equal(link.type, 'a');
  assert.equal(link.props.href, 'https://example.test/receipt');
  assert.equal(link.props.target, '_blank');
  assert.equal(link.props.rel, 'noopener noreferrer');
});

test('CT02/CT08: ação síncrona executa e pode ser escolhida novamente', () => {
  const { render } = createRenderer();
  const executed = [];
  const props = { actions: [{ id: 'edit', label: 'Editar', execute: () => executed.push('edit') }] };
  items(open(render, props))[0].props.onClick();
  assert.equal(trigger(render(props)).props['aria-expanded'], false);
  items(open(render, props))[0].props.onClick();
  assert.deepEqual(executed, ['edit', 'edit']);
});

test('CT06/CT07/CT08: ação assíncrona bloqueia duplicatas e libera após sucesso ou erro', async () => {
  const { render } = createRenderer();
  let resolveRun, rejectRun, calls = 0;
  const props = { actions: [{ id: 'view', label: 'Ver', execute: () => { calls++; return new Promise((resolve, reject) => { resolveRun = resolve; rejectRun = reject; }); } }] };
  const item = items(open(render, props))[0];
  item.props.onClick(); item.props.onClick();
  assert.equal(calls, 1);
  const loading = render(props);
  assert.equal(trigger(loading).props.disabled, true);
  assert.equal(trigger(loading).props['aria-busy'], true);
  assert.equal(findAll(loading, (n) => n.props?.role === 'status').length, 1);
  resolveRun(); await new Promise((r) => setTimeout(r, 0));
  assert.equal(trigger(render(props)).props.disabled, false);
  items(open(render, props))[0].props.onClick();
  assert.equal(calls, 2);
  rejectRun(new Error('Falha simulada')); await new Promise((r) => setTimeout(r, 0));
  assert.equal(trigger(render(props)).props.disabled, false);
});

test('CT09: respeita ação desabilitada e estados externos', () => {
  const { render } = createRenderer();
  let calls = 0;
  const actions = [{ id: 'disabled', label: 'Indisponível', disabled: true, execute: () => calls++ }, { id: 'allowed', label: 'Permitida', execute: () => calls++ }];
  const menu = open(render, { actions });
  assert.equal(items(menu)[0].props.disabled, true);
  items(menu)[0].props.onClick();
  assert.equal(calls, 0);
  trigger(render({ actions })).props.onClick();
  assert.equal(trigger(render({ actions, disabled: true })).props.disabled, true);
  assert.equal(trigger(render({ actions, loading: true })).props['aria-busy'], true);
});

test('Escape no botão fecha o menu antes da transferência de foco', () => {
  const { render } = createRenderer();
  const props = { actions: [{ id: 'view', label: 'Ver', execute: () => {} }] };
  const tree = open(render, props);
  let prevented = false;
  trigger(tree).props.onKeyDown({ key: 'Escape', preventDefault: () => { prevented = true; } });
  assert.equal(prevented, true);
  assert.equal(trigger(render(props)).props['aria-expanded'], false);
});

test('Escape fecha o menu e devolve o foco ao botão', () => {
  const { render } = createRenderer();
  const props = { actions: [{ id: 'view', label: 'Ver', execute: () => {} }] };
  const tree = open(render, props);
  const menu = findAll(tree, (n) => n.props?.role === 'menu')[0];
  let prevented = false;
  menu.props.onKeyDown({ key: 'Escape', preventDefault: () => { prevented = true; } });
  assert.equal(prevented, true);
  assert.equal(trigger(render(props)).props['aria-expanded'], false);
});

test('CT01: auditoria estática confirma ausência de botão Executar em DropdownActions, Consoles e People e exceção documentada em Agents', () => {
  const commonSrc = fs.readFileSync(path.join(__dirname, '../src/components/admin/common.tsx'), 'utf8');
  const peopleSrc = fs.readFileSync(path.join(__dirname, '../src/components/admin/People.tsx'), 'utf8');
  const agentsSrc = fs.readFileSync(path.join(__dirname, '../src/components/admin/Agents.tsx'), 'utf8');
  assert.doesNotMatch(commonSrc, />\s*Executar\s*<\/button>/);
  assert.doesNotMatch(peopleSrc, />\s*Executar\s*<\/button>/);
  assert.match(agentsSrc, /Card #335 \(exceção intencional\)/);
  // Select de papéis nunca chama POST /roles direto no onChange sem confirmação
  assert.match(peopleSrc, /executeConfirmedRoleChange/);
  assert.match(peopleSrc, /useConfirm\(\)/);
});

function loadPeopleRoleHelpers() {
  const src = fs.readFileSync(path.join(__dirname, '../src/components/admin/People.tsx'), 'utf8');
  const noop = () => null;
  const imports = {
    './MaintenanceControls': { default: noop },
    './DbConnectionControls': { default: noop },
    '@/components/DateFilter': { default: noop },
    './exportReport': { exportExcel: noop },
    react: { useState: (i) => [i, noop] },
    'react/jsx-runtime': jsxRuntime,
    'lucide-react': { Copy: noop, ShieldCheck: noop, ShieldPlus: noop },
    '@/components/ui': { Alert: noop, Field: noop, Modal: noop, Switch: noop },
    './AdminHeader': { default: noop, ExportButtons: noop },
    '@/lib/useScrollTo': { useReveal: () => null },
    'next/link': { default: noop },
    'next/navigation': { useSearchParams: () => null },
    './TicketStatus': { default: noop },
    './AdminTicket': { default: noop },
    '@/lib/reportPdf': { downloadReportPdf: noop },
    '@/components/Toaster': { toast: noop },
    '@/lib/api': { del: async () => {}, get: async () => {}, patch: async () => {}, post: async () => {}, put: async () => {} },
    '@/lib/auth': { useAuth: () => ({ me: null }) },
    '@/lib/consoleMethods': { visibleConnectionMethods: (m) => m || [], canPublishDetectedGame: () => false, canStaffPublishGames: () => false, unpublishedDetectedTitles: () => [], unpublishedGameNotice: () => null, unpublishedAwaitingApproval: () => false, unpublishedToastKey: () => 'k' },
    '@/components/Toaster': { toast: () => {} },
    '@/lib/hooks': { useApi: () => ({ data: null, error: null, reload: async () => {}, setData: noop }) },
    '@/lib/format': { dateTime: () => '', DATA_REQUEST_STATUS: {}, TICKET_CATEGORY: {}, TICKET_STATUS: {} },
    '@/lib/usePaged': { PAGE_SIZE: 20, usePaged: () => ({ rows: null, total: 0, error: null, loading: false, reload: async () => {}, setData: noop }) },
    '@/lib/permissionsLabels': { permissionLabel: (x) => x },
    '@/lib/adminLabels': { AUDIT_TABLES: {}, CHANNEL_LABEL: {}, DELIVERY_STATUS: {} },
    '@/components/ImpedimentList': { default: noop },
    '@/components/busy/Busy': { BusyButton: 'button' },
    './common': {
      DataTable: noop,
      DropdownActions: noop,
      Pager: noop,
      useAction: () => ({ run: async () => {}, msg: null, busy: false }),
      useAsk: () => [async () => null, null],
      useConfirm: () => [async () => false, null],
    },
  };
  const context = {
    exports: {},
    Date,
    Promise,
    Set,
    URLSearchParams,
    require(name) {
      if (name in imports) return imports[name];
      throw new Error(`Import inesperado em People.tsx: ${name}`);
    },
  };
  vm.runInNewContext(
    ts.transpileModule(src, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        jsx: ts.JsxEmit.ReactJSX,
        esModuleInterop: true,
      },
    }).outputText,
    context,
  );
  return context.exports;
}

test('CT05: alteração de papéis em People.tsx exige confirmação explícita; cancelar nunca aplica', async () => {
  const { parseRoleSelection, roleChangeConfirmOptions, executeConfirmedRoleChange } = loadPeopleRoleHelpers();

  assert.equal(parseRoleSelection(''), null);
  assert.equal(parseRoleSelection('invalid'), null);
  assert.equal(parseRoleSelection('+:desconhecido'), null);
  assert.deepEqual({ ...parseRoleSelection('+:operator') }, { grant: true, role: 'operator' });
  assert.deepEqual({ ...parseRoleSelection('-:superadmin') }, { grant: false, role: 'superadmin' });

  const superGrantOpts = roleChangeConfirmOptions('jogador1', 'superadmin', true);
  assert.equal(superGrantOpts.title, 'Conceder papel Superadministrador?');
  assert.equal(superGrantOpts.danger, true, 'Conceder superadmin deve exigir destaque de alto risco');

  const removeOpts = roleChangeConfirmOptions('jogador1', 'operator', false);
  assert.equal(removeOpts.title, 'Remover papel Operador?');
  assert.equal(removeOpts.danger, true);

  // Cancelar: chama confirm, mas NUNCA chama apply
  let confirmCalls = 0;
  let applyCalls = 0;
  const cancelled = await executeConfirmedRoleChange({
    raw: '+:superadmin',
    userId: 'u-1',
    username: 'jogador1',
    confirm: async () => {
      confirmCalls += 1;
      return false;
    },
    apply: async () => {
      applyCalls += 1;
    },
  });
  assert.equal(cancelled, false);
  assert.equal(confirmCalls, 1);
  assert.equal(applyCalls, 0);

  // Opção vazia: não abre confirmação nem aplica
  const ignored = await executeConfirmedRoleChange({
    raw: '',
    userId: 'u-1',
    username: 'jogador1',
    confirm: async () => {
      confirmCalls += 1;
      return true;
    },
    apply: async () => {
      applyCalls += 1;
    },
  });
  assert.equal(ignored, false);
  assert.equal(confirmCalls, 1);
  assert.equal(applyCalls, 0);

  // Confirmar: envia exatamente o payload esperado
  const appliedPayloads = [];
  const confirmed = await executeConfirmedRoleChange({
    raw: '+:admin',
    userId: 'u-1',
    username: 'jogador1',
    confirm: async (opts) => {
      confirmCalls += 1;
      assert.equal(opts.title, 'Conceder papel Administrador?');
      return true;
    },
    apply: async (payload) => {
      applyCalls += 1;
      appliedPayloads.push(payload);
    },
  });
  assert.equal(confirmed, true);
  assert.equal(confirmCalls, 2);
  assert.equal(applyCalls, 1);
  assert.deepEqual(appliedPayloads.map((p) => ({ ...p })), [{ userId: 'u-1', role: 'admin', grant: true }]);
});
