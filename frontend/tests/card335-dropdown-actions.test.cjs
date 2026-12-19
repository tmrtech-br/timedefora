const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const jsx = (type, props) => ({ type, props });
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
    'react/jsx-runtime': jsxRuntime,
    '@/components/ui': { Alert: () => null, Field: () => null, Modal: () => null },
    '@/lib/api': { del: async () => {}, safeErrorMessage: (e) => String(e) },
    '@/components/ResponsiveTable.module.css': { default: { cards: 'cards', actions: 'actions' } },
  };
  const context = {
    exports: {},
    Date,
    Promise,
    require(name) {
      if (name in imports) return imports[name];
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

test('CT01/CT03: renderiza somente o select com opção padrão e nenhum botão Executar', () => {
  const { render } = createRenderer();
  let calls = 0;
  const tree = render({
    label: 'Ações de PS5-01',
    actions: [
      { id: 'view', label: 'Ver', execute: () => { calls++; } },
      { id: 'edit', label: 'Editar', execute: () => { calls++; } },
    ],
  });

  const buttons = findAll(tree, (n) => n.type === 'button');
  assert.equal(buttons.length, 0, 'Não deve renderizar botão Executar');

  const selects = findAll(tree, (n) => n.type === 'select');
  assert.equal(selects.length, 1);
  const select = selects[0];
  assert.equal(select.props.value, '');
  assert.equal(select.props['aria-label'], 'Ações de PS5-01');

  const options = findAll(select, (n) => n.type === 'option');
  assert.equal(options[0].props.value, '');
  assert.equal(options[0].props.children, 'Selecione uma ação');

  // CT03: opção padrão não dispara nada
  const fakeTarget = { value: '' };
  select.props.onChange({ target: fakeTarget, currentTarget: fakeTarget });
  assert.equal(calls, 0);
});

test('CT02/CT08: selecionar ação válida síncrona executa na hora e restaura seleção padrão', () => {
  const { render } = createRenderer();
  const executed = [];
  const props = {
    actions: [
      { id: 'edit', label: 'Editar', execute: () => { executed.push('edit'); } },
      { id: 'delete', label: 'Excluir', execute: () => { executed.push('delete'); } },
    ],
  };

  const select = findAll(render(props), (n) => n.type === 'select')[0];
  const fakeTarget = { value: 'edit' };
  select.props.onChange({ target: fakeTarget, currentTarget: fakeTarget });
  assert.deepEqual(executed, ['edit']);
  assert.equal(fakeTarget.value, '', 'Deve restaurar o DOM para a opção padrão imediatamente');

  // CT08: permite selecionar a mesma ação novamente
  const selectAfter = findAll(render(props), (n) => n.type === 'select')[0];
  assert.equal(selectAfter.props.value, '');
  const fakeTarget2 = { value: 'edit' };
  selectAfter.props.onChange({ target: fakeTarget2, currentTarget: fakeTarget2 });
  assert.deepEqual(executed, ['edit', 'edit']);
});

test('CT06/CT07/CT08: ação assíncrona exibe carregamento, bloqueia duplicatas e restaura após sucesso ou erro', async () => {
  const { render } = createRenderer();
  let resolveRun;
  let calls = 0;
  const props = {
    actions: [
      {
        id: 'view',
        label: 'Ver',
        execute: () => {
          calls += 1;
          return new Promise((resolve) => { resolveRun = resolve; });
        },
      },
    ],
  };

  const select1 = findAll(render(props), (n) => n.type === 'select')[0];
  const target1 = { value: 'view' };
  select1.props.onChange({ target: target1, currentTarget: target1 });
  assert.equal(calls, 1);

  // CT06: segunda chamada no mesmo tick (antes do re-render) é bloqueada por inFlightRef
  const targetDupSameTick = { value: 'view' };
  select1.props.onChange({ target: targetDupSameTick, currentTarget: targetDupSameTick });
  assert.equal(calls, 1);

  // Durante processamento: feedback de carregamento + disabled + aria-busy
  const loadingTree = render(props);
  const loadingSelect = findAll(loadingTree, (n) => n.type === 'select')[0];
  assert.equal(loadingSelect.props.disabled, true);
  assert.equal(loadingSelect.props['aria-busy'], true);
  const statusIndicator = findAll(loadingTree, (n) => n.props?.role === 'status');
  assert.equal(statusIndicator.length, 1);

  // CT06: tentativa durante estado loading também é ignorada
  const targetDupDuringLoading = { value: 'view' };
  loadingSelect.props.onChange({ target: targetDupDuringLoading, currentTarget: targetDupDuringLoading });
  assert.equal(calls, 1);

  // Conclusão com sucesso: restaura estado e permite re-selecionar
  resolveRun();
  await new Promise((r) => setTimeout(r, 0));

  const doneTree = render(props);
  const doneSelect = findAll(doneTree, (n) => n.type === 'select')[0];
  assert.equal(doneSelect.props.disabled, false);
  assert.equal(doneSelect.props['aria-busy'], undefined);
  assert.equal(doneSelect.props.value, '');

  // CT07/CT08: rejeição também libera estado e permite tentar de novo
  let rejectRun;
  const errorProps = {
    actions: [
      {
        id: 'fail',
        label: 'Falhar',
        execute: () => {
          calls += 1;
          return new Promise((_res, rej) => { rejectRun = rej; });
        },
      },
    ],
  };
  const errSelect = findAll(render(errorProps), (n) => n.type === 'select')[0];
  const errTarget = { value: 'fail' };
  errSelect.props.onChange({ target: errTarget, currentTarget: errTarget });
  assert.equal(calls, 2);
  rejectRun(new Error('Falha simulada'));
  await new Promise((r) => setTimeout(r, 0));

  const recoveredSelect = findAll(render(errorProps), (n) => n.type === 'select')[0];
  assert.equal(recoveredSelect.props.disabled, false);
  assert.equal(recoveredSelect.props.value, '');
});

test('CT09: respeita ações desabilitadas, inexistentes e estado disabled/loading externo', () => {
  const { render } = createRenderer();
  let calls = 0;
  const actions = [
    { id: 'disabled-act', label: 'Indisponível', disabled: true, execute: () => { calls++; } },
    { id: 'allowed', label: 'Permitida', execute: () => { calls++; } },
  ];

  const select = findAll(render({ actions }), (n) => n.type === 'select')[0];
  select.props.onChange({ target: { value: 'disabled-act' }, currentTarget: { value: 'disabled-act' } });
  select.props.onChange({ target: { value: 'inexistente' }, currentTarget: { value: 'inexistente' } });
  assert.equal(calls, 0);

  const disabledSelect = findAll(render({ actions, disabled: true }), (n) => n.type === 'select')[0];
  disabledSelect.props.onChange({ target: { value: 'allowed' }, currentTarget: { value: 'allowed' } });
  assert.equal(calls, 0);

  const loadingSelect = findAll(render({ actions, loading: true }), (n) => n.type === 'select')[0];
  assert.equal(loadingSelect.props.disabled, true);
  assert.equal(loadingSelect.props['aria-busy'], true);
  loadingSelect.props.onChange({ target: { value: 'allowed' }, currentTarget: { value: 'allowed' } });
  assert.equal(calls, 0);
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
    '@/lib/reportPdf': { downloadReportPdf: noop },
    '@/components/Toaster': { toast: noop },
    '@/lib/api': { del: async () => {}, get: async () => {}, patch: async () => {}, post: async () => {}, put: async () => {} },
    '@/lib/auth': { useAuth: () => ({ me: null }) },
    '@/lib/consoleMethods': { visibleConnectionMethods: (m) => m || [], canPublishDetectedGame: () => false, canStaffPublishGames: () => false, unpublishedDetectedTitles: () => [], unpublishedGameNotice: () => null, unpublishedAwaitingApproval: () => false, unpublishedToastKey: () => 'k' },
    '@/components/Toaster': { toast: () => {} },
    '@/lib/hooks': { useApi: () => ({ data: null, error: null, reload: async () => {}, setData: noop }) },
    '@/lib/format': { dateTime: () => '', DATA_REQUEST_STATUS: {}, TICKET_CATEGORY: {}, TICKET_STATUS: {} },
    '@/lib/permissionsLabels': { permissionLabel: (x) => x },
    './common': {
      DataTable: noop,
      DropdownActions: noop,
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
