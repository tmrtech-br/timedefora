const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const jsx = (type, props) => ({ type, props });
const jsxRuntime = { jsx, jsxs: jsx, Fragment: Symbol('Fragment') };

function loadApi() {
  const src = fs.readFileSync(path.join(__dirname, '../src/lib/api.ts'), 'utf8');
  const context = { exports: {}, Headers, AbortSignal, Date, fetch: async () => Response.json({}) };
  vm.runInNewContext(
    ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText,
    context,
  );
  return context.exports;
}

function loadConsolesModule({ useApiImpl }) {
  const apiMod = loadApi();
  const iconStub = new Proxy({}, { get: (_t, prop) => String(prop) });
  const src = fs.readFileSync(path.join(__dirname, '../src/components/admin/Consoles.tsx'), 'utf8');
  const imports = {
    '@/components/NativeConnection': { default: () => null, nativePayload: () => ({}), useNativeSelection: () => ({}) },
    '@/components/Ps5CloudBinding': { default: () => null },
    '@/lib/ps5Cloud': { CLOUD_STATUS_LABEL: {}, CLOUD_STATUS_TONE: {}, cloudMissingBanner: () => null, unifiedCloudFields: () => ({}) },
    '@/lib/features': { useFeatures: () => ({}) },
    '@/components/DateFilter': { default: () => null },
    '@/components/admin/ConsoleHours': { default: () => null },
    '@/components/owner/OwnerHours': { AvailabilityCalendar: () => null },
    '@/components/owner/InstalledGames': { default: () => null, inventoryExpired: () => false },
    './InstalledGameRegisterModal': { default: () => null },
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
    'react/jsx-runtime': jsxRuntime,
    'lucide-react': iconStub,
    '@/components/LaunchScripts': { default: () => null },
    '@/components/busy/Busy': { BusyOverlay: () => null },
    '@/lib/detectionRefresh': { useDetectionRefresh: () => {} },
    '@/components/DigitCodeField': { default: () => null },
    '@/components/ui': { Alert: ({ children }) => children, Field: () => null, FieldHelp: () => null, Modal: () => null, StatusPill: () => null },
    './AdminHeader': { default: () => null },
    '@/lib/api': apiMod,
    '@/lib/auth': { useAuth: () => ({ me: null }) },
    '@/lib/useSeesMoney': { useSeesMoney: () => true },
    '@/lib/consoleMethods': { visibleConnectionMethods: (m) => m || [], canPublishDetectedGame: () => false, canStaffPublishGames: () => false, unpublishedDetectedTitles: () => [], unpublishedGameNotice: () => null, unpublishedAwaitingApproval: () => false, unpublishedToastKey: () => 'k' },
    '@/components/Toaster': { toast: () => {} },
    '@/lib/hooks': { useApi: useApiImpl },
    '@/lib/format': { dateTime: () => '', money: () => '' },
    './common': {
      DataTable: () => null,
      DropdownActions: ({ actions }) => jsx('div', { children: actions.map((action) => jsx('button', { children: action.label, disabled: action.disabled, onClick: action.execute })) }),
      FIELD_LABELS: {},
      fromLocalInput: (v) => v,
      useAction: () => ({ run: async () => {}, msg: null, busy: false }),
      useConfirm: () => [async () => false, null],
    },
  };
  const context = {
    exports: {},
    Date,
    require: (name) => {
      if (name in imports) return imports[name];
      throw new Error(`Import inesperado: ${name}`);
    },
  };
  vm.runInNewContext(
    ts.transpileModule(src, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
    }).outputText,
    context,
  );
  return { mod: context.exports, apiMod };
}

function collectText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(collectText).join('');
  if (typeof node === 'object') {
    if (typeof node.type === 'function') return collectText(node.type(node.props || {}));
    return collectText(node.props?.children);
  }
  return '';
}

test('canHaveCloudSuspension só habilita polling para PS5 com método com agente', () => {
  const { mod } = loadConsolesModule({
    useApiImpl: () => ({ data: null, error: null, loading: false, reload: async () => {}, setData: () => {} }),
  });
  assert.equal(mod.canHaveCloudSuspension({ platform_code: 'PS5', connection: { method: 'unconfigured', agent_id: null } }), false);
  assert.equal(mod.canHaveCloudSuspension({ platform_code: 'PS5', connection: { method: 'remote_play_native', agent_id: null } }), false);
  assert.equal(mod.canHaveCloudSuspension({ platform_code: 'PS5', connection: { method: 'simulated', agent_id: null } }), false);
  assert.equal(mod.canHaveCloudSuspension({ platform_code: 'PS5', connection: { method: 'native_remote_play', agent_id: null } }), false);
  assert.equal(mod.canHaveCloudSuspension({ platform_code: 'PS5', connection: null }), false);
  assert.equal(mod.canHaveCloudSuspension({ platform_code: 'PS4', connection: { method: 'remote_play_native', agent_id: 'a1' } }), false);
  assert.equal(mod.canHaveCloudSuspension({ platform_code: 'PS5', connection: { method: 'remote_play_native', agent_id: 'a1' } }), true);
  assert.equal(mod.canHaveCloudSuspension({ platform_code: 'PS5', connection: { method: 'remote_play_native' } }), true);
});

test('CloudSuspension não faz polling nem exibe linha para console não configurado ou sem suspensão ativa', () => {
  const apiPaths = [];
  const { mod } = loadConsolesModule({
    useApiImpl: (p) => {
      apiPaths.push(p);
      return { data: { active: false, blocked_until: null }, error: null, loading: false, reload: async () => {}, setData: () => {} };
    },
  });

  const unconfigured = mod.CloudSuspension({ console: { id: 'c1', name: 'PS5-0001-TMA', configured: false }, onChange: () => {} });
  assert.equal(unconfigured, null);
  assert.equal(apiPaths[0], null);

  const inactive = mod.CloudSuspension({ console: { id: 'c2', name: 'PS5-02', configured: true }, onChange: () => {} });
  assert.equal(inactive, null);
  assert.equal(apiPaths[1], '/admin/consoles/c2/cloud-suspension');
});

test('CloudSuspension não polui a tela com falhas transitórias do polling e mantém suspensão ativa conhecida', () => {
  const { apiMod } = loadConsolesModule({
    useApiImpl: () => ({ data: null, error: null, loading: false, reload: async () => {}, setData: () => {} }),
  });

  const transientErrors = [
    new apiMod.ApiError(0, { detail: 'Tempo limite excedido ao conectar ao servidor.', code: 'timeout' }),
    new apiMod.ApiError(0, { detail: 'Sem conexão com o servidor.', code: 'network' }),
    new apiMod.ApiError(502, { detail: 'Serviço temporariamente indisponível. Tente novamente em instantes.', code: 'service_unavailable' }),
    new apiMod.ApiError(503, { detail: 'Indisponível', code: 'service_unavailable' }),
    new apiMod.ApiError(504, { detail: 'Timeout', code: 'service_unavailable' }),
  ];

  for (const error of transientErrors) {
    const { mod } = loadConsolesModule({
      useApiImpl: () => ({ data: null, error, loading: false, reload: async () => {}, setData: () => {} }),
    });
    assert.equal(mod.CloudSuspension({ console: { id: 'c1', name: 'PS5-01' }, onChange: () => {} }), null);
  }

  // Após já ter carregado status inativo, um 502 no polling seguinte não polui a linha
  {
    const err502 = new apiMod.ApiError(502, { detail: 'Agente indisponível', code: 'agent_unavailable' });
    const { mod } = loadConsolesModule({
      useApiImpl: () => ({ data: { active: false, blocked_until: null }, error: err502, loading: false, reload: async () => {}, setData: () => {} }),
    });
    assert.equal(mod.CloudSuspension({ console: { id: 'c1', name: 'PS5-01' }, onChange: () => {} }), null);
  }

  // Após já ter carregado suspensão ativa, uma falha transitória mantém a ação disponível
  {
    const err502 = new apiMod.ApiError(502, { detail: 'Serviço indisponível', code: 'service_unavailable' });
    const { mod } = loadConsolesModule({
      useApiImpl: () => ({ data: { active: true, blocked_until: '2100-01-01T15:00:00Z' }, error: err502, loading: false, reload: async () => {}, setData: () => {} }),
    });
    const text = collectText(mod.CloudSuspension({ console: { id: 'c1', name: 'PS5-01' }, onChange: () => {} }));
    assert.match(text, /Abertura pela nuvem suspensa/);
    assert.match(text, /Liberar suspensão/);
    assert.doesNotMatch(text, /Serviço indisponível/);
  }

  // Falha real de agente indisponível na carga inicial continua visível sem botão de liberação
  {
    const errAgent = new apiMod.ApiError(502, { detail: 'Agente indisponível', code: 'agent_unavailable' });
    const { mod } = loadConsolesModule({
      useApiImpl: () => ({ data: null, error: errAgent, loading: false, reload: async () => {}, setData: () => {} }),
    });
    const text = collectText(mod.CloudSuspension({ console: { id: 'c1', name: 'PS5-01' }, onChange: () => {} }));
    assert.equal(text.trim(), 'Suspensão cloud: Agente indisponível');
  }
});


test('CloudSuspension combina a liberação apenas quando ativa com as ações da linha', () => {
  let offered;
  const renderChild = (action) => { offered = action; return null; };
  const { mod } = loadConsolesModule({ useApiImpl: () => ({ data: { active: true, blocked_until: '2100-01-01T15:00:00Z' }, error: null, loading: false, reload: async () => {}, setData: () => {} }) });
  collectText(mod.CloudSuspension({ console: { id: 'c1', name: 'PS5', configured: true }, onChange: () => {}, children: renderChild }));
  assert.equal(offered.label, 'Liberar suspensão');
  collectText(mod.CloudSuspension({ console: { id: 'c1', name: 'PS5', configured: false }, onChange: () => {}, children: renderChild }));
  assert.equal(offered, null);
});
