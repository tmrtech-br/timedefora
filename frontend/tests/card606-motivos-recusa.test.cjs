const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const read = (file) => readFileSync(path.join(__dirname, '..', file), 'utf8');

function jsx(type, props) {
  return { type, props: props || {} };
}

function collectText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(' ');
  return collectText(node.props?.children);
}

function walk(node, fn) {
  if (node == null || typeof node !== 'object') return;
  if (Array.isArray(node)) {
    for (const item of node) walk(item, fn);
    return;
  }
  fn(node);
  if (node.props?.children !== undefined) walk(node.props.children, fn);
}

function loadTs(relPath, mocks) {
  const source = read(relPath);
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
    },
  });
  const mod = { exports: {} };
  const req = (spec) => {
    if (spec in mocks) return mocks[spec];
    throw new Error(`Unmocked import ${spec} in ${relPath}`);
  };
  vm.runInNewContext(outputText, {
    exports: mod.exports,
    module: mod,
    require: req,
    Promise,
    String,
    Number,
    Boolean,
    Array,
    Object,
  });
  return mod.exports;
}

function loadRejectionReasons(listData = []) {
  const states = [];
  let idx = 0;
  const react = {
    useState: (init) => {
      const i = idx++;
      if (!(i in states)) states[i] = typeof init === 'function' ? init() : init;
      return [states[i], (v) => { states[i] = typeof v === 'function' ? v(states[i]) : v; }];
    },
  };
  const mod = loadTs('src/components/admin/RejectionReasons.tsx', {
    react,
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'Fragment' },
    '@/components/busy/Busy': { BusyButton: 'BusyButton' },
    '@/components/ui': { Alert: 'Alert', BlockError: 'BlockError', Field: 'Field', Modal: 'Modal', Switch: 'Switch' },
    '@/lib/api': { patch: async () => ({}), post: async () => ({}) },
    '@/lib/hooks': { useApi: () => ({ data: listData, error: null, reload: async () => {} }) },
    './AdminHeader': { default: 'AdminHeader' },
    './common': {
      DataTable: 'DataTable',
      DropdownActions: 'DropdownActions',
      need: (ok, msg) => { if (!ok) throw new Error(msg); },
      useAction: () => ({ run: async (fn) => { await fn(); }, msg: null, busy: false }),
    },
  });
  return { mod, reset: () => { idx = 0; } };
}

function loadRejectModal({ me, reasonsData }) {
  const states = [];
  let idx = 0;
  const react = {
    useState: (init) => {
      const i = idx++;
      if (!(i in states)) states[i] = typeof init === 'function' ? init() : init;
      return [states[i], (v) => { states[i] = typeof v === 'function' ? v(states[i]) : v; }];
    },
  };
  const { mod: reasonsMod } = loadRejectionReasons();
  const mod = loadTs('src/components/admin/StreamerApplications.tsx', {
    react,
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'Fragment' },
    'next/link': { default: 'Link' },
    '@/components/busy/Busy': { BusyButton: 'BusyButton' },
    '@/components/ui': { Alert: 'Alert', BlockError: 'BlockError', Field: 'Field', Modal: 'Modal', Skeleton: 'Skeleton', Switch: 'Switch' },
    '@/lib/api': { ApiError: Error, del: async () => ({}), post: async () => ({ email_sent: true }) },
    '@/lib/auth': { useAuth: () => ({ me }) },
    '@/lib/format': { dateTime: (v) => String(v ?? '') },
    '@/lib/hooks': { useApi: () => ({ data: reasonsData, error: null, reload: async () => {} }) },
    '@/lib/streamerApplication': { AUDIENCES: [], PLATFORMS: [], labelOf: () => '', maskName: (v) => v, maskWhatsapp: (v) => v },
    './common': {
      DataTable: 'DataTable',
      DropdownActions: 'DropdownActions',
      FilterBar: 'FilterBar',
      need: (ok, msg) => { if (!ok) throw new Error(msg); },
      useAction: () => ({ run: async (fn) => { await fn(); }, msg: null, busy: false }),
      useAsk: () => [async () => '', null],
    },
    './RejectionReasons': reasonsMod,
    './StreamerApplications.module.css': { default: {} },
  });
  return { RejectModal: mod.RejectModal, reset: () => { idx = 0; } };
}

test('Card 606: item "Motivos de recusa" está no grupo Sistema do admin com a mesma permissão de Streamers', () => {
  const layout = read('src/app/admin/layout.tsx');
  assert.match(layout, /\['motivos-recusa',\s*'Motivos de recusa',\s*'admin'\]/);
  const sistemaLine = layout.split('\n').find((line) => line.includes("['Sistema',"));
  assert.ok(sistemaLine, 'Grupo Sistema deve existir em layout.tsx');
  assert.ok(sistemaLine.includes("'motivos-recusa'"), 'motivos-recusa deve estar no grupo Sistema');
  assert.match(layout, /'motivos-recusa':\s*'financeiro'/);
  assert.match(layout, /'motivos-recusa':\s*[A-Z]\w+/);

  const sectionPage = read('src/app/admin/[section]/page.tsx');
  assert.ok(sectionPage.includes("import RejectionReasons from '@/components/admin/RejectionReasons';"));
  assert.match(sectionPage, /'motivos-recusa':\s*RejectionReasons/);
});

test('Card 606: tela Streamers não mantém mais a aba Motivos de recusa', () => {
  const streamers = read('src/components/admin/Streamers.tsx');
  assert.ok(!streamers.includes('RejectionReasons'), 'Streamers não deve mais renderizar RejectionReasons');
  assert.ok(!streamers.includes("setTab('reasons')"), 'Aba reasons deve ter sido removida de Streamers');
  assert.ok(!streamers.includes('Motivos de recusa'), 'Botão da aba Motivos de recusa deve sair de Streamers');
});

test('Card 606: canManageRejectionReasons replica exatamente a permissão da tela atual (admin/superadmin + menu:financeiro)', () => {
  const { mod } = loadRejectionReasons();
  assert.equal(typeof mod.canManageRejectionReasons, 'function');
  assert.equal(mod.canManageRejectionReasons(null), false);
  assert.equal(mod.canManageRejectionReasons({ roles: ['client'], permission_overrides: {} }), false);
  assert.equal(mod.canManageRejectionReasons({ roles: ['operator'], permission_overrides: {} }), false);
  assert.equal(mod.canManageRejectionReasons({ roles: ['admin'], permission_overrides: {} }), true);
  assert.equal(mod.canManageRejectionReasons({ roles: ['admin'], permission_overrides: { 'menu:financeiro': false } }), false);
  assert.equal(mod.canManageRejectionReasons({ roles: ['admin'], permission_overrides: { 'level:admin': false } }), false);
  assert.equal(mod.canManageRejectionReasons({ roles: ['superadmin'], permission_overrides: {} }), true);
  assert.equal(mod.canManageRejectionReasons({ roles: ['superadmin'], permission_overrides: { 'menu:financeiro': false } }), true);
  assert.equal(mod.canManageRejectionReasons({ roles: ['superadmin'], permission_overrides: { 'level:admin': false } }), false);
});

test('Card 606: RejectionReasons exibe cabeçalho do grupo Sistema, aviso fixo e estrutura preparada para outros usos', () => {
  const { mod, reset } = loadRejectionReasons([
    { id: 'r1', title: 'Fora do perfil', text: 'No momento não seguimos com a parceria.', active: true, position: 1 },
  ]);
  assert.equal(mod.REJECTION_REASONS_PATH, '/admin/motivos-recusa');
  assert.ok(Array.isArray(mod.REJECTION_REASON_SCOPES));
  assert.equal(mod.REJECTION_REASON_SCOPES.length, 1);
  assert.equal(mod.REJECTION_REASON_SCOPES[0].id, 'streamer_application');
  assert.equal(mod.REJECTION_REASON_SCOPES[0].endpoint, '/admin/streamers/rejection-reasons');

  reset();
  const tree = mod.default();
  let header = null;
  const warnings = [];
  walk(tree, (n) => {
    if (n.type === 'AdminHeader') header = n;
    if (n.type === 'Alert' && n.props.kind === 'warn') warnings.push(collectText(n));
  });
  assert.ok(header, 'Deve renderizar AdminHeader');
  assert.equal(header.props.eyebrow, 'Sistema');
  assert.equal(header.props.title, 'Motivos de recusa');
  assert.ok(
    warnings.some((w) => w.includes('O texto vai ao candidato; não cite terceiros, suspeitas, antifraude nem características pessoais.')),
    'Aviso fixo obrigatório deve aparecer na tela',
  );
});

test('Card 606: janela Recusar continua só escolhendo da lista e mostra atalho "Gerenciar motivos" só para quem tem permissão', () => {
  const row = { id: 'a1', name: 'Fulana' };
  const reasonsData = [
    { id: 'r1', title: 'Perfil ainda inicial', text: 'Acompanhe os critérios e tente novamente no futuro.', active: true, position: 1 },
    { id: 'r2', title: 'Inativo', text: 'Não deve aparecer na lista de recusa.', active: false, position: 2 },
  ];

  // Admin com permissão vê o atalho e apenas <select> (sem textarea nem cadastro inline)
  const adminRun = loadRejectModal({ me: { roles: ['admin'], permission_overrides: {} }, reasonsData });
  adminRun.reset();
  const adminTree = adminRun.RejectModal({ row, onDone: () => {}, onClose: () => {} });
  const links = [];
  const options = [];
  let hasTextarea = false;
  walk(adminTree, (n) => {
    if (n.type === 'Link') links.push({ href: n.props.href, text: collectText(n) });
    if (n.type === 'option') options.push(collectText(n));
    if (n.type === 'textarea') hasTextarea = true;
  });
  assert.equal(hasTextarea, false, 'Janela Recusar não pode ter campo de texto livre');
  assert.deepEqual(options, ['Selecione o motivo', 'Perfil ainda inicial']);
  assert.ok(
    links.some((l) => l.href === '/admin/motivos-recusa' && /gerenciar motivos/i.test(l.text)),
    'Admin com permissão deve ver atalho "Gerenciar motivos" para /admin/motivos-recusa',
  );

  // Admin sem menu:financeiro não vê o atalho
  const deniedRun = loadRejectModal({ me: { roles: ['admin'], permission_overrides: { 'menu:financeiro': false } }, reasonsData });
  deniedRun.reset();
  const deniedTree = deniedRun.RejectModal({ row, onDone: () => {}, onClose: () => {} });
  const deniedLinks = [];
  walk(deniedTree, (n) => { if (n.type === 'Link') deniedLinks.push(n); });
  assert.equal(deniedLinks.length, 0, 'Quem não tem permissão não deve ver o atalho Gerenciar motivos');

  // Lista sem motivos ativos não cita mais a aba antiga
  const emptyRun = loadRejectModal({ me: { roles: ['admin'], permission_overrides: {} }, reasonsData: [] });
  emptyRun.reset();
  const emptyTree = emptyRun.RejectModal({ row, onDone: () => {}, onClose: () => {} });
  const emptyText = collectText(emptyTree);
  assert.ok(!emptyText.includes('aba Motivos de recusa'), 'Aviso de lista vazia não deve citar a aba antiga');
  assert.ok(emptyText.includes('Sistema → Motivos de recusa'));
});
