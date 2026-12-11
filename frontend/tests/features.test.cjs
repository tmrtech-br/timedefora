const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

class FakeApiError extends Error {
  constructor(status, body) {
    super(typeof body?.detail === 'string' ? body.detail : 'Erro API');
    this.status = status;
    this.code = String(body?.code || 'error');
    this.data = body || {};
  }
}

function loadFeaturesHarness(options = {}) {
  const src = fs.readFileSync(path.join(__dirname, '../src/lib/features.ts'), 'utf8');
  let now = options.initialNow ?? 1_000;
  let apiCalls = 0;
  let intervalId = 0;
  const intervals = new Map();
  const docListeners = new Map();
  let visibilityState = 'visible';

  const effects = [];
  const cleanups = [];
  const subscribed = new Set();

  const reactStub = {
    useCallback: (fn) => fn,
    useEffect: (fn) => {
      effects.push(fn);
    },
    useSyncExternalStore: (subscribe, getSnapshot, getServerSnapshot) => {
      if (options.ssr) return getServerSnapshot();
      const unsub = subscribe(() => {});
      subscribed.add(unsub);
      return getSnapshot();
    },
  };

  const apiStub = async (url, init) => {
    apiCalls += 1;
    return options.onApi(url, init, apiCalls);
  };

  const context = {
    exports: {},
    Promise,
    Set,
    Error,
    AbortController,
    window: options.ssr ? undefined : {},
    document: options.ssr
      ? undefined
      : {
          get visibilityState() {
            return visibilityState;
          },
          addEventListener(event, cb) {
            if (!docListeners.has(event)) docListeners.set(event, new Set());
            docListeners.get(event).add(cb);
          },
          removeEventListener(event, cb) {
            docListeners.get(event)?.delete(cb);
          },
        },
    performance: {
      now: () => now,
    },
    setTimeout,
    clearTimeout,
    setInterval: (fn, ms) => {
      intervalId += 1;
      intervals.set(intervalId, { fn, ms });
      return intervalId;
    },
    clearInterval: (id) => {
      intervals.delete(id);
    },
    require: (name) => {
      if (name === 'react') return reactStub;
      if (name === './api') return { api: apiStub, ApiError: FakeApiError };
      throw new Error(`Import inesperado: ${name}`);
    },
  };

  const transpiled = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
  }).outputText;

  vm.runInNewContext(transpiled, context);

  return {
    mod: context.exports,
    getApiCalls: () => apiCalls,
    advanceNow: (ms) => {
      now += ms;
    },
    getIntervals: () => intervals,
    setVisibility: (next) => {
      visibilityState = next;
    },
    triggerVisibilityChange: () => {
      for (const cb of docListeners.get('visibilitychange') || []) cb();
    },
    flushEffects: () => {
      while (effects.length) {
        const fn = effects.shift();
        const cleanup = fn();
        if (typeof cleanup === 'function') cleanups.push(cleanup);
      }
    },
    unsubscribeAll: () => {
      for (const unsub of subscribed) unsub();
      subscribed.clear();
      while (cleanups.length) cleanups.pop()();
    },
  };
}

test('deduplica chamadas simultâneas em voo e reaproveita cache dentro do TTL', async () => {
  let resolveFetch;
  const h = loadFeaturesHarness({
    onApi: () => new Promise((resolve) => { resolveFetch = resolve; }),
  });

  const p1 = h.mod.ensureFeatures();
  const p2 = h.mod.ensureFeatures();
  const p3 = h.mod.ensureFeatures();

  assert.equal(h.getApiCalls(), 1, 'Chamadas simultâneas devem disparar apenas 1 requisição');
  assert.strictEqual(p1, p2);
  assert.strictEqual(p2, p3);

  const payload = { controls_menu_enabled: true, public_streams_enabled: true, disabled_platforms: [] };
  resolveFetch(payload);
  const [r1, r2, r3] = await Promise.all([p1, p2, p3]);
  assert.deepEqual(r1, payload);
  assert.deepEqual(r2, payload);
  assert.deepEqual(r3, payload);

  // Dentro do TTL (60s): não dispara nova requisição
  h.advanceNow(59_000);
  const r4 = await h.mod.ensureFeatures();
  assert.deepEqual(r4, payload);
  assert.equal(h.getApiCalls(), 1);

  // Após expirar TTL: dispara exatamente 1 nova requisição
  h.advanceNow(1_001);
  const updatedPromise = h.mod.ensureFeatures();
  assert.equal(h.getApiCalls(), 2);
  resolveFetch({ ...payload, controls_menu_enabled: false });
  const r5 = await updatedPromise;
  assert.equal(r5.controls_menu_enabled, false);
});

test('múltiplos assinantes compartilham 1 timer de polling e param ao desmontar', async () => {
  const h = loadFeaturesHarness({
    onApi: async (_url, _init, n) => ({ controls_menu_enabled: n === 1, disabled_platforms: [] }),
  });

  h.mod.useFeaturesState();
  h.mod.useFeatures();
  h.mod.useFeatures();
  h.flushEffects();

  assert.equal(h.getIntervals().size, 1, 'Deve existir apenas 1 timer compartilhado para todos os componentes');
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(h.getApiCalls(), 1);

  // Timer dispara polling apenas quando visível
  const [{ fn }] = h.getIntervals().values();
  h.setVisibility('hidden');
  fn();
  assert.equal(h.getApiCalls(), 1);

  h.setVisibility('visible');
  fn();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(h.getApiCalls(), 2);

  h.unsubscribeAll();
  assert.equal(h.getIntervals().size, 0, 'Timer deve ser removido quando não há assinantes');
});

test('invalidateFeatures revalida imediatamente mesmo se houver requisição antiga em voo', async () => {
  const resolvers = [];
  const h = loadFeaturesHarness({
    onApi: () => new Promise((resolve) => { resolvers.push(resolve); }),
  });

  h.mod.useFeaturesState();
  h.flushEffects();
  assert.equal(h.getApiCalls(), 1);

  // Admin salva parâmetro enquanto a 1ª requisição ainda está em voo
  const invPromise = h.mod.invalidateFeatures();
  assert.equal(h.getApiCalls(), 1);

  // 1ª resposta volta com flag antiga
  resolvers[0]({ controls_menu_enabled: false, disabled_platforms: [] });
  await new Promise((r) => setTimeout(r, 0));

  // Deve ter disparado automaticamente a 2ª requisição pós-invalidação
  assert.equal(h.getApiCalls(), 2);
  resolvers[1]({ controls_menu_enabled: true, disabled_platforms: [] });
  const latest = await invPromise;
  assert.equal(latest.controls_menu_enabled, true);

  h.unsubscribeAll();
});

test('erro de rede não envenena cache e mantém dados anteriores em revalidação', async () => {
  let failNext = true;
  const h = loadFeaturesHarness({
    onApi: async () => {
      if (failNext) throw new FakeApiError(500, { detail: 'Erro temporário' });
      return { controls_menu_enabled: true, disabled_platforms: [] };
    },
  });

  const first = h.mod.useFeaturesState();
  assert.equal(first.loading, true);
  await h.mod.ensureFeatures();
  assert.equal(h.getApiCalls(), 1);

  // Falha inicial não bloqueia nova tentativa imediata
  failNext = false;
  const stateAfterErr = h.mod.useFeaturesState();
  assert.equal(stateAfterErr.data, null);
  assert.equal(stateAfterErr.error.status, 500);
  assert.equal(stateAfterErr.loading, false);

  await h.mod.ensureFeatures();
  assert.equal(h.getApiCalls(), 2);
  const loaded = h.mod.useFeaturesState();
  assert.equal(loaded.data.controls_menu_enabled, true);
  assert.equal(loaded.error, null);

  // Falha posterior preserva último dado válido
  failNext = true;
  await loaded.reload();
  const afterBgErr = h.mod.useFeaturesState();
  assert.equal(afterBgErr.data.controls_menu_enabled, true);
  assert.equal(afterBgErr.error.status, 500);

  h.unsubscribeAll();
});

test('SSR retorna snapshot vazio e não dispara requisições no servidor', async () => {
  const h = loadFeaturesHarness({
    ssr: true,
    onApi: async () => ({ controls_menu_enabled: true, disabled_platforms: [] }),
  });

  const ssrState = h.mod.useFeaturesState();
  assert.deepEqual(ssrState.data, null);
  assert.equal(ssrState.error, null);
  assert.equal(ssrState.loading, true);
  const res = await h.mod.ensureFeatures();
  assert.equal(res, null);
  assert.equal(h.getApiCalls(), 0);
});

test('invalidateFeatures sem assinantes e com voo pré-save não marca resposta antiga como fresca', async () => {
  const resolvers = [];
  const h = loadFeaturesHarness({
    onApi: () => new Promise((resolve) => { resolvers.push(resolve); }),
  });

  const staleFlight = h.mod.ensureFeatures();
  assert.equal(h.getApiCalls(), 1);

  // Sem assinantes ativos, invalida enquanto a requisição pré-save ainda está em voo
  await h.mod.invalidateFeatures();
  assert.equal(h.getApiCalls(), 1);

  // Resposta pré-save chega depois da invalidação
  resolvers[0]({ controls_menu_enabled: false, disabled_platforms: [] });
  await staleFlight;

  // Não deve ficar fresca por 60s; próximo ensureFeatures busca os dados atualizados
  const freshPromise = h.mod.ensureFeatures();
  assert.equal(h.getApiCalls(), 2);
  resolvers[1]({ controls_menu_enabled: true, disabled_platforms: [] });
  const fresh = await freshPromise;
  assert.equal(fresh.controls_menu_enabled, true);
});

test('reload com requisição antiga em voo agenda nova busca e resolve com o estado atualizado', async () => {
  const resolvers = [];
  const h = loadFeaturesHarness({
    onApi: () => new Promise((resolve) => { resolvers.push(resolve); }),
  });

  const { reload } = h.mod.useFeaturesState();
  h.flushEffects();
  assert.equal(h.getApiCalls(), 1);

  // Dispara reload explícito enquanto o carregamento inicial ainda está em voo
  const r1 = reload();
  const r2 = reload();
  assert.equal(h.getApiCalls(), 1);

  // Resposta inicial antiga chega primeiro
  resolvers[0]({ controls_menu_enabled: false, disabled_platforms: [] });
  await new Promise((r) => setTimeout(r, 0));

  // Deve ter encadeado exatamente 1 nova busca para o reload (deduplicando r1 e r2)
  assert.equal(h.getApiCalls(), 2);
  resolvers[1]({ controls_menu_enabled: true, disabled_platforms: [] });
  await Promise.all([r1, r2]);

  assert.equal(h.mod.useFeatures().controls_menu_enabled, true);
  h.unsubscribeAll();
});
