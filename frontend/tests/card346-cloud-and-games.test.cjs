const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');

function loadTs(relPath, mocks = {}) {
  const full = path.join(__dirname, '..', relPath);
  const src = fs.readFileSync(full, 'utf8');
  const js = ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText;
  const mod = { exports: {} };
  const customRequire = (spec) => {
    if (Object.prototype.hasOwnProperty.call(mocks, spec)) return mocks[spec];
    if (spec === 'react/jsx-runtime') {
      return {
        Fragment: React.Fragment,
        jsx: (type, props, key) => React.createElement(type, key !== undefined ? { ...props, key } : props),
        jsxs: (type, props, key) => React.createElement(type, key !== undefined ? { ...props, key } : props),
      };
    }
    return require(spec);
  };
  vm.runInNewContext(js, { module: mod, exports: mod.exports, require: customRequire });
  return mod.exports;
}

function walkText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(walkText).join(' ');
  if (typeof node === 'object' && node.props) return walkText(node.props.children);
  return '';
}

function findAll(node, pred, out = []) {
  if (!node || typeof node !== 'object') return out;
  if (Array.isArray(node)) {
    for (const item of node) findAll(item, pred, out);
    return out;
  }
  if (pred(node)) out.push(node);
  if (node.props && node.props.children) findAll(node.props.children, pred, out);
  return out;
}

const cloud = loadTs('src/lib/ps5Cloud.ts');

test('card 346: pickMatchingCloudOption pré-seleciona somente quando inequívoco e ignora duplicados', () => {
  const opts = [
    { name: 'PS5 Sala', platform: 'PS5', cloud_ready: true, duplicate_name: false, previously_linked_on_hardware: false, option_id: 'opt-sala' },
    { name: 'PS5 Quarto', platform: 'PS5', cloud_ready: true, duplicate_name: false, previously_linked_on_hardware: true, option_id: 'opt-quarto' },
  ];
  assert.equal(cloud.pickMatchingCloudOption('ps5 sala', opts)?.option_id, 'opt-sala');
  assert.equal(cloud.pickMatchingCloudOption('', opts)?.option_id, 'opt-quarto');

  const ambiguous = [
    { name: 'PS5 A', platform: 'PS5', cloud_ready: true, duplicate_name: false, previously_linked_on_hardware: false, option_id: 'opt-a' },
    { name: 'PS5 B', platform: 'PS5', cloud_ready: true, duplicate_name: false, previously_linked_on_hardware: false, option_id: 'opt-b' },
  ];
  assert.equal(cloud.pickMatchingCloudOption('Outro Nome', ambiguous), null);

  const duplicates = [
    { name: 'PS5', platform: 'PS5', cloud_ready: true, duplicate_name: true, previously_linked_on_hardware: false, option_id: null },
    { name: 'PS5', platform: 'PS5', cloud_ready: true, duplicate_name: true, previously_linked_on_hardware: false, option_id: null },
  ];
  assert.equal(cloud.pickMatchingCloudOption('PS5', duplicates), null);

  const single = [
    { name: 'PS5 Único', platform: 'PS5', cloud_ready: true, duplicate_name: false, previously_linked_on_hardware: false, option_id: 'opt-only' },
  ];
  assert.equal(cloud.pickMatchingCloudOption('Nome Diferente', single)?.option_id, 'opt-only');
});

test('card 346: unifiedCloudFields exige opção e confirmação explícita booleana, sem DUID', () => {
  assert.deepEqual({ ...cloud.unifiedCloudFields({ optionId: 'opt-1', confirmed: false }) }, {});
  assert.deepEqual({ ...cloud.unifiedCloudFields({ optionId: '', confirmed: true }) }, {});
  const payload = { ...cloud.unifiedCloudFields({ optionId: 'opt-1', confirmed: true }) };
  assert.deepEqual(payload, { ps5_cloud_option_id: 'opt-1', ps5_cloud_confirmed: true });
  assert.equal('duid' in payload, false);
  assert.equal('ps5_cloud_duid' in payload, false);
});

test('card 346: Ps5CloudBinding fica recolhido quando ativo e protege contra agente/conta não salvos', () => {
  const reactMock = {
    useEffect: () => {},
    useRef: (v) => ({ current: v }),
    useState: (init) => [typeof init === 'function' ? init() : init, () => {}],
  };
  const Ps5CloudBinding = loadTs('src/components/Ps5CloudBinding.tsx', {
    '@/components/owner/OwnerActionRecovery': { OwnerActionRecovery: () => null },
    '@/components/busy/Busy': { BusyButton: 'button', BusyOverlay: () => null },
    react: reactMock,
    '@/components/ui': {
      Alert: ({ children }) => React.createElement('div', { 'data-alert': true }, children),
      Field: ({ label, children }) => React.createElement('label', null, label, children),
      Modal: ({ children }) => React.createElement('div', null, children),
      StatusPill: ({ status }) => React.createElement('span', null, status),
    },
    '@/lib/api': { ApiError: class ApiError extends Error {}, del: async () => {}, post: async () => {}, put: async () => {}, safeErrorMessage: (e) => String(e) },
    '@/lib/features': { useFeatures: () => ({ psapp_link_enabled: false }) },
    '@/lib/format': { dateTime: String },
    '@/lib/ps5Cloud': cloud,
  }).default;

  const activeTree = Ps5CloudBinding({
    consoleId: 'c1',
    scope: 'admin',
    accountId: 'a1',
    agentId: 'ag1',
    summary: { status: 'active', display_name: 'PS5 Sala', confirmed_at: '2026-12-15', approved_at: '2026-12-15', revision: 2, psapp_ready: true },
    onChanged: () => {},
  });
  const activeText = walkText(activeTree);
  assert.match(activeText, /PS5 Sala/);
  assert.match(activeText, /rev\.\s+2/);
  assert.match(activeText, /Gerenciar/);
  assert.doesNotMatch(activeText, /Consultar PS5 no PlayStation App/);

  const unsavedTree = Ps5CloudBinding({
    consoleId: 'c1',
    scope: 'admin',
    accountId: 'a1',
    agentId: 'ag1',
    requiresSavedConnection: true,
    unifiedInForm: false,
    summary: { status: 'missing', display_name: null, confirmed_at: null, approved_at: null, revision: null, psapp_ready: true },
    onChanged: () => {},
  });
  const unsavedText = walkText(unsavedTree);
  assert.match(unsavedText, /Salve primeiro o agente e a conta PSN/);
});

test('card 346: InstalledGames e Consoles exibem rótulo claro para jogo instalado ainda sem detecção neste console', () => {
  const reactMock = {
    useEffect: () => {},
    useId: () => 'id-1',
    useRef: (v) => ({ current: v }),
    useState: (init) => [typeof init === 'function' ? init() : init, () => {}],
  };
  const InstalledGames = loadTs('src/components/owner/InstalledGames.tsx', {
    react: reactMock,
    'lucide-react': { PackagePlus: () => null, RefreshCw: () => null },
    '@/components/ui': {
      Alert: ({ children }) => React.createElement('div', null, children),
      Field: ({ children }) => React.createElement('label', null, children),
      Modal: ({ children }) => React.createElement('div', null, children),
    },
    '@/components/admin/common': { useAction: () => ({ run: async () => {}, msg: null, busy: false }) },'@/components/busy/Busy': { BusyButton: 'button' }, '@/components/busy/useActing': { useActing: () => ({ act: (_key, task) => task() }) },
    '@/lib/gameMetadataAutofill': {}, '@/components/admin/Games': {}, '@/components/TitleCombobox': { default: () => null },
    '@/lib/api': { post: async () => ({}) },
    '@/lib/format': { dateTime: (s) => s },
  }).default;

  const tree = InstalledGames({
    scope: 'admin',
    accountId: 'acc-1',
    consoleId: 'con-1',
    inventory: {
      result: 'success',
      captured_at: '2026-12-15T10:00:00Z',
      expires_at: '2099-01-01T00:00:00Z',
      games: [
        { id: 'g1', title: 'Gran Turismo 7', detected: false },
        { id: 'g2', title: 'Astro Bot', detected: true },
      ],
      pending: [],
    },
    onRefreshed: () => {},
  });
  const text = walkText(tree);
  assert.match(text, /Gran Turismo 7/);
  assert.match(text, /Instalado no PS5 - ainda sem detecção neste console/);
  assert.doesNotMatch(text, /Gran Turismo 7\s*·\s*aguardando detecção/);
  assert.match(text, /Astro Bot/);
  assert.match(text, /detecção aprovada/);

  const consolesSrc = fs.readFileSync(path.join(__dirname, '../src/components/admin/Consoles.tsx'), 'utf8');
  assert.match(consolesSrc, /Instalado no PS5 - ainda sem detecção neste console/);
  assert.match(consolesSrc, /unifiedCloudFields\(\{ optionId: cloudOptionId, confirmed: cloudConfirmed \}\)/);

  const ownerSrc = fs.readFileSync(path.join(__dirname, '../src/components/owner/OwnerConnection.tsx'), 'utf8');
  assert.match(ownerSrc, /unifiedCloudFields\(\{ optionId: cloudOptionId, confirmed: cloudConfirmed \}\)/);
  assert.match(ownerSrc, /unifiedInForm=\{needsOption\}/);

  const nativeSrc = fs.readFileSync(path.join(__dirname, '../src/components/NativeConnection.tsx'), 'utf8');
  assert.match(nativeSrc, /ps5-cloud-options/);
  assert.match(nativeSrc, /nextCloudSelection/); // helper puro que encapsula pickMatchingCloudOption (card 350)
  const checkboxes = findAll(tree, () => false);
  assert.equal(checkboxes.length, 0);
});
