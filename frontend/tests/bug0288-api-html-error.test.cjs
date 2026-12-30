const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const GENERIC_UNAVAILABLE = 'Serviço temporariamente indisponível. Tente novamente em instantes.';
const CLOUDFLARE_502_HTML = '<!DOCTYPE html><html lang="en-US"><head><title>502 Bad Gateway</title></head><body><h1>Bad gateway</h1></body></html>';

const jsx = (type, props) => ({ type, props });
const jsxRuntime = { jsx, jsxs: jsx, Fragment: Symbol('Fragment') };

function loadApi(fetchImpl) {
  const src = fs.readFileSync(path.join(__dirname, '../src/lib/api.ts'), 'utf8');
  const context = {
    exports: {},
    Headers,
    AbortSignal,
    Date,
    fetch: fetchImpl,
  };
  vm.runInNewContext(
    ts.transpileModule(src, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    }).outputText,
    context,
  );
  return context.exports;
}

function loadModule(relPath, imports = {}) {
  const src = fs.readFileSync(path.join(__dirname, '../src', relPath), 'utf8');
  const context = {
    exports: {},
    Date,
    require: (name) => {
      if (name in imports) return imports[name];
      if (name === 'react-dom') return { createPortal: (child) => child };
      if (name === '@/components/busy/Busy') return { BusyOverlay: () => null };
      if (name === 'next/link') return (props) => jsx('a', props);
      throw new Error(`Import inesperado: ${name}`);
    },
  };
  vm.runInNewContext(
    ts.transpileModule(src, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
    }).outputText,
    context,
  );
  return context.exports;
}

function collectText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(collectText).join('');
  if (typeof node === 'object') {
    if (typeof node.type === 'function') {
      return collectText(node.type(node.props || {}));
    }
    return collectText(node.props?.children);
  }
  return '';
}

test('api() converte 502/503/504 com HTML em ApiError seguro preservando status HTTP', async () => {
  for (const status of [502, 503, 504]) {
    const { get, ApiError } = loadApi(async () => new Response(CLOUDFLARE_502_HTML, {
      status,
      headers: { 'Content-Type': 'text/html; charset=UTF-8' },
    }));
    await assert.rejects(
      get('/admin/consoles/c1/cloud-suspension'),
      (err) => {
        assert(err instanceof ApiError, `Esperava ApiError para status ${status}`);
        assert.equal(err.status, status);
        assert.equal(err.message, GENERIC_UNAVAILABLE);
        assert.doesNotMatch(err.message, /<!doctype|<html|<head|<body/i);
        assert.doesNotMatch(JSON.stringify(err.data), /<!doctype|<html/i);
        return true;
      },
    );
  }
});

test('api() converte corpo não JSON e 5xx sem JSON válido de erro em mensagem genérica segura', async () => {
  const cases = [
    {
      name: '502 texto puro',
      res: () => new Response('502 Bad Gateway', { status: 502, headers: { 'Content-Type': 'text/plain' } }),
      status: 502,
    },
    {
      name: '500 corpo vazio',
      res: () => new Response('', { status: 500 }),
      status: 500,
    },
    {
      name: '503 JSON vazio sem detail',
      res: () => Response.json({}, { status: 503 }),
      status: 503,
    },
    {
      name: '502 JSON com HTML em detail',
      res: () => Response.json({ detail: CLOUDFLARE_502_HTML }, { status: 502 }),
      status: 502,
    },
    {
      name: '404 página HTML de proxy',
      res: () => new Response('<html><body>404 Not Found</body></html>', { status: 404, headers: { 'Content-Type': 'text/html' } }),
      status: 404,
    },
    {
      name: '200 OK com HTML inesperado',
      res: () => new Response(CLOUDFLARE_502_HTML, { status: 200, headers: { 'Content-Type': 'text/html' } }),
      status: 200,
    },
    {
      name: '500 JSON array inválido como erro',
      res: () => Response.json(['erro interno'], { status: 500 }),
      status: 500,
    },
  ];

  for (const tc of cases) {
    const { get, ApiError } = loadApi(async () => tc.res());
    await assert.rejects(
      get('/admin/consoles'),
      (err) => {
        assert(err instanceof ApiError, tc.name);
        assert.equal(err.status, tc.status, tc.name);
        assert.equal(err.message, GENERIC_UNAVAILABLE, tc.name);
        assert.doesNotMatch(err.message, /<!doctype|<html|Bad Gateway/i, tc.name);
        return true;
      },
    );
  }
});

test('api() mantém erros JSON legítimos e respostas 2xx válidas intactos', async () => {
  {
    const { post, ApiError } = loadApi(async () => Response.json(
      { detail: 'Dados inválidos.', code: 'validation_error', fields: { reason: 'Muito curto.' } },
      { status: 422 },
    ));
    await assert.rejects(
      post('/admin/consoles/c1/cloud-suspension/release', { reason: 'oi' }),
      (err) => {
        assert(err instanceof ApiError);
        assert.equal(err.status, 422);
        assert.equal(err.code, 'validation_error');
        assert.equal(err.message, 'Dados inválidos.');
        assert.deepEqual({ ...err.fields }, { reason: 'Muito curto.' });
        return true;
      },
    );
  }

  {
    const { post } = loadApi(async () => Response.json(
      { detail: 'Valor deve ser < 100 e > 0.', code: 'invalid_range' },
      { status: 400 },
    ));
    await assert.rejects(
      post('/admin/pricing'),
      (err) => err.status === 400 && err.message === 'Valor deve ser < 100 e > 0.',
    );
  }

  {
    const { get } = loadApi(async () => Response.json(
      { detail: 'Console ocupado no momento.', code: 'console_busy' },
      { status: 503 },
    ));
    await assert.rejects(
      get('/admin/consoles/c1'),
      (err) => err.status === 503 && err.code === 'console_busy' && err.message === 'Console ocupado no momento.',
    );
  }

  {
    const { get } = loadApi(async () => Response.json([{ id: 'c1', name: 'PS5-01' }], { status: 200 }));
    const data = await get('/admin/consoles');
    assert.deepEqual(JSON.parse(JSON.stringify(data)), [{ id: 'c1', name: 'PS5-01' }]);
  }

  {
    const { del } = loadApi(async () => new Response(null, { status: 204 }));
    const data = await del('/admin/consoles/c1');
    assert.deepEqual(JSON.parse(JSON.stringify(data)), {});
  }
});

test('api() preserva comportamento das rotas PSN do #283', async () => {
  const { post } = loadApi(async () => new Response(CLOUDFLARE_502_HTML, {
    status: 502,
    headers: { 'Content-Type': 'text/html' },
  }));
  await assert.rejects(
    post('/admin/psn-accounts/acc-1/app-link/start'),
    (err) => err.status === 503 && err.code === 'psn_unavailable' && /vínculo PSN/.test(err.message),
  );

  const { post: postAccountErr } = loadApi(async () => Response.json(
    { detail: 'Conta bloqueada', code: 'account_blocked' },
    { status: 400 },
  ));
  await assert.rejects(
    postAccountErr('/admin/psn-accounts/acc-1/app-link/start'),
    (err) => err.status === 400 && err.code === 'account_blocked' && err.message === 'Conta bloqueada',
  );
});

test('api() preserva Retry-After do cabeçalho HTTP em respostas 429 fora das rotas PSN', async () => {
  {
    const { get, ApiError } = loadApi(async () => Response.json(
      { detail: 'Muitas tentativas.', code: 'rate_limited' },
      { status: 429, headers: { 'Retry-After': '42' } },
    ));
    await assert.rejects(
      get('/streamer/sales?pagina=2'),
      (err) => err instanceof ApiError && err.status === 429 && err.code === 'rate_limited' && err.data.retry_after === 42,
    );
  }
  {
    const { get, ApiError } = loadApi(async () => new Response('', {
      status: 429,
      headers: { 'Retry-After': '15' },
    }));
    await assert.rejects(
      get('/streamer/payouts?pagina=2'),
      (err) => err instanceof ApiError && err.status === 429 && err.code === 'rate_limited' && err.data.retry_after === 15,
    );
  }
});

function renderCloudSuspension(error, listing = false) {
  const apiMod = loadApi(async () => Response.json({}));
  const iconStub = new Proxy({}, { get: (_t, prop) => String(prop) });
  const mod = loadModule('components/admin/Consoles.tsx', {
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
    '@/lib/hooks': { useApi: () => ({ data: null, error, loading: false, reload: async () => {}, setData: () => {} }) },
    '@/lib/format': { dateTime: () => '', money: () => '' },
    './common': {
      DataTable: loadModule('components/admin/common.tsx', {
        react: { useEffect: () => {}, useRef: () => ({ current: null }), useState: (init) => [init, () => {}] },
        'react/jsx-runtime': jsxRuntime,
        '@/components/ui': { Alert: ({ children }) => children },
        '@/lib/api': apiMod,
        '@/components/ResponsiveTable.module.css': { default: {} },
      }).DataTable,
      DropdownActions: () => null,
      FIELD_LABELS: {},
      fromLocalInput: (v) => v,
      useAction: () => ({ run: async () => {}, msg: null, busy: false }),
      useConfirm: () => [async () => false, null],
    },
  });
  assert.equal(typeof mod.CloudSuspension, 'function', 'CloudSuspension deve ser exportado para teste');
  if (listing) return collectText(mod.default({}));
  return collectText(mod.CloudSuspension({ console: { id: 'c1', name: 'PS5-01' }, onChange: () => {} }));
}


test('Consoles mostra mensagem amigavel na listagem quando API retorna 502 HTML', async () => {
  const { get } = loadApi(async () => new Response(CLOUDFLARE_502_HTML, {
    status: 502, headers: { 'Content-Type': 'text/html' },
  }));
  await assert.rejects(get('/admin/consoles'), (error) => {
    const listingText = renderCloudSuspension(error, true);
    assert.ok(listingText.includes(GENERIC_UNAVAILABLE));
    assert.doesNotMatch(listingText, /<!doctype|<html|Bad Gateway/i);
    return true;
  });
});

test('CloudSuspension não exibe HTML cru nem para erro inesperado fora do ApiError', () => {
  const apiMod = loadApi(async () => Response.json({}));

  const rawHtmlText = renderCloudSuspension(new Error(CLOUDFLARE_502_HTML));
  assert.equal(rawHtmlText, `Suspensão cloud: ${GENERIC_UNAVAILABLE}`);
  assert.doesNotMatch(rawHtmlText, /<!doctype|<html/i);

  const apiErrText = renderCloudSuspension(new apiMod.ApiError(502, { detail: CLOUDFLARE_502_HTML }));
  assert.equal(apiErrText, `Suspensão cloud: ${GENERIC_UNAVAILABLE}`);

  const legitText = renderCloudSuspension(new apiMod.ApiError(403, { detail: 'Permissão insuficiente.' }));
  assert.equal(legitText, 'Suspensão cloud: Permissão insuficiente.');
});

test('DataTable e ErrorBox/Alert no admin sanitizam HTML cru em erros inesperados', () => {
  const apiMod = loadApi(async () => Response.json({}));
  const uiMod = loadModule('components/ui.tsx', {
    react: {
      cloneElement: (el) => el,
      isValidElement: () => false,
      useEffect: () => {},
      useId: () => 'id',
      useRef: () => ({ current: null }),
      useState: (init) => [typeof init === 'function' ? init() : init, () => {}],
    },
    'react/jsx-runtime': jsxRuntime,
    'lucide-react': { Loader2: () => null },
    '@/lib/api': apiMod,
    '@/app/configuracoes/settings.module.css': { default: {} },
    './Toaster': {
      SystemAlert: ({ children }) => ({ type: 'div', props: { children } }),
      InlineNotice: ({ children }) => ({ type: 'div', props: { children } }),
      updateNoticeDialog: () => {},
    },
  });

  const commonMod = loadModule('components/admin/common.tsx', {
    react: {
      useEffect: () => {},
      useRef: () => ({ current: null }),
      useState: (init) => [typeof init === 'function' ? init() : init, () => {}],
    },
    'react/jsx-runtime': jsxRuntime,
    '@/components/ui': uiMod,
    '@/lib/api': apiMod,
    '@/components/ResponsiveTable.module.css': { default: { cards: 'cards', actions: 'actions' } },
  });

  const tableHtmlErr = collectText(commonMod.DataTable({ rows: null, cols: [], error: CLOUDFLARE_502_HTML }));
  assert.equal(tableHtmlErr, GENERIC_UNAVAILABLE);
  assert.doesNotMatch(tableHtmlErr, /<!doctype|<html/i);

  const tableLegitErr = collectText(commonMod.DataTable({ rows: null, cols: [], error: 'Falha ao carregar lista.' }));
  assert.equal(tableLegitErr, 'Falha ao carregar lista.');

  const boxHtmlErr = collectText(uiMod.ErrorBox({ error: new Error(CLOUDFLARE_502_HTML) }));
  assert.equal(boxHtmlErr.trim(), GENERIC_UNAVAILABLE);

  const alertHtmlErr = collectText(uiMod.Alert({ kind: 'error', inline: true, children: CLOUDFLARE_502_HTML }));
  assert.equal(alertHtmlErr, GENERIC_UNAVAILABLE);

  const alertLegitErr = collectText(uiMod.Alert({ kind: 'error', inline: true, children: 'Acesso negado.' }));
  assert.equal(alertLegitErr, 'Acesso negado.');
});

test('useAction sanitiza erro HTML inesperado e preserva campos de validação legítimos', async () => {
  const apiMod = loadApi(async () => Response.json({}));
  let latestMsg = null;
  const commonMod = loadModule('components/admin/common.tsx', {
    react: {
      useEffect: () => {},
      useRef: () => ({ current: null }),
      useState: (init) => {
        const val = typeof init === 'function' ? init() : init;
        return [val, (next) => { if (next && typeof next === 'object' && 't' in next) latestMsg = next; }];
      },
    },
    'react/jsx-runtime': jsxRuntime,
    '@/components/ui': { Alert: ({ children }) => children, Field: () => null, Modal: () => null },
    '@/lib/api': apiMod,
    '@/components/ResponsiveTable.module.css': { default: { cards: 'cards', actions: 'actions' } },
  });

  const action = commonMod.useAction();
  await action.run(async () => { throw new Error(CLOUDFLARE_502_HTML); });
  assert.equal(latestMsg?.k, 'error');
  assert.equal(latestMsg?.t, GENERIC_UNAVAILABLE);
  assert.doesNotMatch(latestMsg?.t || '', /<!doctype|<html/i);

  latestMsg = null;
  await action.run(async () => {
    throw new apiMod.ApiError(422, { detail: 'Verifique os dados.', fields: { reason: 'Campo obrigatório.' } });
  });
  assert.equal(latestMsg?.k, 'error');
  assert.equal(latestMsg?.t, 'Verifique os dados. Corrija: Motivo/justificativa (obrigatório).');
});
