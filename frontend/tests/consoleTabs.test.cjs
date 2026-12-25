const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const jsx = (type, props) => ({ type, props });
const runtime = { jsx, jsxs: jsx, Fragment: Symbol('Fragment') };

function load(file, imports = {}, extra = '') {
  const context = {
    exports: {},
    require: (name) => {
      if (name in imports) return imports[name];
      throw Error(`Import inesperado: ${name}`);
    },
  };
  vm.runInNewContext(
    ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8') + extra, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
    }).outputText,
    context,
  );
  return context.exports;
}

const iconStub = new Proxy({}, { get: (_t, prop) => String(prop) });
const inventoryHelpers = load('components/owner/InstalledGames.tsx', {
  react: {}, 'react/jsx-runtime': runtime, 'lucide-react': iconStub,
  '@/components/ui': {}, '@/lib/gameMetadataAutofill': {}, '@/components/admin/Games': {}, '@/components/TitleCombobox': {}, '@/lib/api': {},
  '@/lib/format': {}, '@/components/admin/common': {},'@/components/busy/Busy': { BusyButton: 'button' }, '@/components/busy/useActing': { useActing: () => ({ act: (_key, task) => task() }) },
});
let inventoryError = null;
function InstalledGames() {}

const { consoleTabs, ConsoleWindows } = load('components/admin/Consoles.tsx', {
  '@/components/NativeConnection': { default: () => null, nativePayload: () => ({}), useNativeSelection: () => ({}) },
  '@/components/Ps5CloudBinding': { default: () => null },
  '@/lib/ps5Cloud': { CLOUD_STATUS_LABEL: {}, CLOUD_STATUS_TONE: {}, cloudMissingBanner: () => null, unifiedCloudFields: () => ({}) },
  '@/lib/features': { useFeatures: () => ({}) },
  '@/components/admin/ConsoleHours': { default: () => null },
  '@/components/owner/OwnerHours': { AvailabilityCalendar: () => null },
  '@/components/owner/InstalledGames': { ...inventoryHelpers, __esModule: true, default: InstalledGames },
  './InstalledGameRegisterModal': { default: () => null },
  '@/components/DigitCodeField': { default: () => null },
  '@/components/DateFilter': { default: () => null },
  '@/app/configuracoes/settings.module.css': { default: {} },
  '@/components/admin/ProgressModal': { CONSOLE_TESTS: [], ProgressModal: () => null },
  '@/components/console-edit/ConsoleEditShell': {},
  react: {
    createContext: () => ({ Provider: () => null }),
    useContext: () => null,
    useEffect: () => {},
    useId: () => 'id',
    useState: (init) => [typeof init === 'function' ? init() : init, () => {}],
  },
  'react/jsx-runtime': runtime,
  'lucide-react': iconStub,
  '@/components/LaunchScripts': { default: () => null },
  '@/components/busy/Busy': { BusyOverlay: () => null },
  '@/lib/detectionRefresh': { useDetectionRefresh: () => {} },
  '@/components/ui': { Alert: () => null, Field: () => null, FieldHelp: () => null, Modal: () => null, StatusPill: () => null },
  './AdminHeader': { default: () => null },
  '@/lib/api': { del: async () => {}, get: async () => ({}), patch: async () => {}, post: async () => {}, put: async () => {} },
  '@/lib/auth': { useAuth: () => ({ me: null }) },
  '@/lib/useSeesMoney': { useSeesMoney: () => true },
  '@/lib/consoleMethods': { visibleConnectionMethods: (m) => m || [], canPublishDetectedGame: () => false, canStaffPublishGames: () => false, unpublishedDetectedTitles: () => [], unpublishedGameNotice: () => null, unpublishedAwaitingApproval: () => false, unpublishedToastKey: () => 'k' },
  '@/components/Toaster': { toast: () => {} },
  '@/lib/hooks': { useApi: (url) => ({ data: null,
    error: url?.includes('/games?console_id=') ? inventoryError : null,
    loading: false, reload: async () => {} }) },
  '@/lib/format': { dateTime: () => '', money: () => '' },
  './common': { DataTable: () => null, FIELD_LABELS: {}, fromLocalInput: (v) => v, useAction: () => ({ run: async () => {}, msg: null, busy: false }), useConfirm: () => [async () => false, null] },
}, '\nexport { ConsoleWindows };');

test('card 327: falha inicial mantém painel e botão de atualização no vínculo admin', () => {
  const children = (node) => !node || typeof node !== 'object' ? [] :
    [node, ...[node.props?.children].flat(Infinity).flatMap(children)];
  for (const status of [503, 404]) {
    inventoryError = { status, message: 'Indisponível' };
    const c = baseConsole({ connection: { psn_account_id: 'account' } });
    const tree = ConsoleWindows({ c, group: 'g', onChange() {} });
    const panel = children(tree).find((n) => n.type === InstalledGames);
    assert.equal(Boolean(panel), status === 503);
    if (panel) {
      assert.equal(panel.props.scope, 'admin');
      assert.equal(panel.props.accountId, 'account');
      assert.equal(panel.props.inventory.result, 'unavailable');
    }
  }
  inventoryError = null;
});

function baseConsole(overrides = {}) {
  return {
    id: 'c1',
    code: 'PS5-01',
    name: 'PlayStation 5',
    platform_code: 'PS5',
    status: 'online',
    is_published: false,
    model: 'CFI-1214A',
    serial_number: null,
    location: '',
    description: '',
    connection: {
      method: 'unconfigured',
      connection_status: 'unconfigured',
      agent_id: null,
      validated_at: null,
      video_validated_at: null,
      audio_validated_at: null,
      control_validated_at: null,
      heartbeat_validated_at: null,
    },
    tests: [],
    last_health: null,
    current_assignment: null,
    current_assignments: [],
    active_session: null,
    pairing: null,
    method_history: [],
    operating_starts_at: null,
    operating_ends_at: null,
    hours: [],
    publication_games: { offered_count: 0, excluded_games: [] },
    ...overrides,
  };
}

test('card 352: detecção usa todos os jogos da tela e mostra pendência parcial', () => {
  for (const [total, recognized, done, warning] of [[2, 2, true, false], [2, 1, false, true], [2, 0, false, true], [0, 0, false, false]]) {
    const tabs = consoleTabs(baseConsole({ publication_games: {
      offered_count: 0, excluded_games: [], detection: { total_count: total, recognized_count: recognized },
    } }));
    const tab = tabs.find((t) => t.title === 'Detectar jogo no console');
    assert.equal(tab.done, done);
    assert.equal(tab.warning, warning);
  }
});

function tabDone(tabs, title) {
  const tab = tabs.find((t) => t.title === title);
  assert(tab, `Aba não encontrada: ${title}`);
  return Boolean(tab.done);
}

test('sem configuração: nenhuma das três abas tem check (cadastro novo e edição)', () => {
  for (const onboarding of [false, true]) {
    for (const c of [null, baseConsole()]) {
      const tabs = consoleTabs(c, { onboarding });
      assert.equal(tabDone(tabs, 'Vínculo de jogos'), false);
      assert.equal(tabDone(tabs, 'Horário de funcionamento'), false);
      assert.equal(tabDone(tabs, 'Detectar jogo no console'), false);
    }
  }
});

test('horário de funcionamento: check com hours ou operating_starts_at; sem restrição sem check', () => {
  const withHours = consoleTabs(baseConsole({ hours: [{ weekday: 1, opens_at: '08:00', closes_at: '22:00' }] }));
  assert.equal(tabDone(withHours, 'Horário de funcionamento'), true);
  assert.equal(withHours.find((t) => t.title === 'Horário de funcionamento').hint, 'Configurado');

  const withPeriod = consoleTabs(baseConsole({ operating_starts_at: '2026-01-01T00:00:00Z' }));
  assert.equal(tabDone(withPeriod, 'Horário de funcionamento'), true);
  assert.equal(withPeriod.find((t) => t.title === 'Horário de funcionamento').hint, 'Configurado');

  const cleared = consoleTabs(baseConsole({ hours: [], operating_starts_at: null }));
  assert.equal(tabDone(cleared, 'Horário de funcionamento'), false);
  assert.equal(cleared.find((t) => t.title === 'Horário de funcionamento').hint, 'Sem restrição');
});

test('vínculo de jogos: check quando há vínculo atual ou futuro; some quando removido', () => {
  const withCurrent = consoleTabs(baseConsole({ current_assignments: [{ title: 'FC 25', ends_at: '2026-12-31T00:00:00Z' }] }));
  assert.equal(tabDone(withCurrent, 'Vínculo de jogos'), true);

  const withFutureUnapproved = consoleTabs(baseConsole({
    publication_games: { offered_count: 0, excluded_games: [{ game_id: 'g1', title: 'FC 25' }] },
  }));
  assert.equal(tabDone(withFutureUnapproved, 'Vínculo de jogos'), true);

  const removed = consoleTabs(baseConsole({
    current_assignments: [],
    current_assignment: null,
    publication_games: { offered_count: 0, excluded_games: [] },
  }));
  assert.equal(tabDone(removed, 'Vínculo de jogos'), false);
});

test('detectar jogo no console: check só quando há reconhecimento aprovado; some quando removido', () => {
  const onlyUnapproved = consoleTabs(baseConsole({
    publication_games: { offered_count: 0, excluded_games: [{ game_id: 'g1', title: 'FC 25' }] },
  }));
  assert.equal(tabDone(onlyUnapproved, 'Detectar jogo no console'), false);

  const approved = consoleTabs(baseConsole({
    publication_games: { offered_count: 1, excluded_games: [] },
  }));
  assert.equal(tabDone(approved, 'Detectar jogo no console'), true);

  const removed = consoleTabs(baseConsole({
    publication_games: { offered_count: 0, excluded_games: [{ game_id: 'g1', title: 'FC 25' }] },
  }));
  assert.equal(tabDone(removed, 'Detectar jogo no console'), false);
});

test('funciona igual no modo onboarding após criar console', () => {
  const tabs = consoleTabs(
    baseConsole({
      hours: [{ weekday: 2, opens_at: '10:00', closes_at: '20:00' }],
      current_assignments: [{ title: 'God of War', ends_at: '2026-12-31T00:00:00Z' }],
      publication_games: { offered_count: 1, excluded_games: [] },
    }),
    { onboarding: true },
  );
  assert.equal(tabDone(tabs, 'Vínculo de jogos'), true);
  assert.equal(tabDone(tabs, 'Horário de funcionamento'), true);
  assert.equal(tabDone(tabs, 'Detectar jogo no console'), true);
});
