const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

function loadTs(relFile, mocks = {}) {
  const full = path.join(__dirname, '../src', relFile);
  const code = ts.transpileModule(fs.readFileSync(full, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const context = { exports: {}, crypto: globalThis.crypto, Intl, Date, require: (name) => (name in mocks ? mocks[name] : require(name)) };
  vm.runInNewContext(code, context);
  return context.exports;
}

async function loadHelpers() {
  return import('../src/lib/streamerPix.mjs');
}

test('S2b: data sem hora em America/Fortaleza e tratamento de data histórica desconhecida (migração 144)', async () => {
  const {
    formatStreamerPixDate,
    formatStreamerPixUpdatedLabel,
    formatStreamerPixDisplay,
    HISTORICAL_PIX_DATE_LABEL,
  } = await loadHelpers();

  // 2026-12-30T01:30:00Z em UTC-3 (America/Fortaleza) é 29/12/2026, sem hora.
  const dateOnly = formatStreamerPixDate('2026-12-30T01:30:00Z');
  assert.equal(dateOnly, '29/12/2026');
  assert.doesNotMatch(dateOnly, /:/);

  assert.equal(formatStreamerPixDate(null), null);
  assert.equal(formatStreamerPixDate(''), null);
  assert.equal(formatStreamerPixDate('invalida'), null);

  // Migração 144: chave antiga tem updated_at = null -> texto explícito sem inventar data.
  assert.equal(formatStreamerPixUpdatedLabel(null, true), HISTORICAL_PIX_DATE_LABEL);
  assert.equal(formatStreamerPixUpdatedLabel('2026-12-29T18:31:00+00:00', true), '29/12/2026');
  assert.equal(formatStreamerPixUpdatedLabel(null, false), null);

  // Exibição mascarada com tipo amigável.
  assert.equal(formatStreamerPixDisplay({ has_pix: true, pix_masked: '••••st', pix_key_type: 'email' }), '••••st (E-mail)');
  assert.equal(formatStreamerPixDisplay({ has_pix: true, pix_masked: '••••90', pix_key_type: 'evp' }), '••••90 (Chave aleatória)');
  assert.equal(formatStreamerPixDisplay({ has_pix: false, pix_masked: null, pix_key_type: null }), null);
});

test('S2b: payload estrito para PUT /streamer/pix (extra=forbid) e mapeamento seguro de erros', async () => {
  const { buildStreamerPixPayload, classifyStreamerPixError } = await loadHelpers();

  const withPassword = buildStreamerPixPayload({
    pixType: 'phone',
    pixKey: '(11) 91234-5678',
    hasPassword: true,
    currentPassword: 'SenhaSegura123',
  });
  assert.deepEqual(Object.keys(withPassword).sort(), ['current_password', 'pix_key', 'pix_key_type']);
  assert.deepEqual(withPassword, {
    pix_key_type: 'phone',
    pix_key: '+5511912345678',
    current_password: 'SenhaSegura123',
  });
  assert.equal('kind' in withPassword, false);

  const withCode = buildStreamerPixPayload({
    pixType: 'random',
    pixKey: '123e4567-e89b-12d3-a456-426614174000',
    hasPassword: false,
    confirmationCode: '1234-5678',
  });
  assert.deepEqual(Object.keys(withCode).sort(), ['confirmation_code', 'pix_key', 'pix_key_type']);
  assert.deepEqual(withCode, {
    pix_key_type: 'evp',
    pix_key: '123e4567-e89b-12d3-a456-426614174000',
    confirmation_code: '12345678',
  });

  assert.equal(classifyStreamerPixError({ code: 'mfa_required', status: 403 }).kind, 'mfa');
  assert.equal(classifyStreamerPixError({ code: 'terms_required', status: 403 }).kind, 'terms');
  assert.equal(classifyStreamerPixError({ code: 'streamer_terms_required', status: 403 }).kind, 'terms');
  assert.equal(classifyStreamerPixError({ code: 'email_not_verified', status: 403 }).kind, 'email');
  assert.equal(classifyStreamerPixError({ code: 'streamer_not_linked', status: 403 }).kind, 'unlinked');
  assert.equal(classifyStreamerPixError({ code: 'invalid_pix_key', status: 422 }).kind, 'validation');
  const badPass = classifyStreamerPixError({ code: 'invalid_password', status: 403 });
  assert.equal(badPass.kind, 'auth');
  assert.equal(badPass.text, 'Senha atual incorreta.');
  assert.equal(classifyStreamerPixError({ code: 'invalid_confirmation', status: 403 }).kind, 'auth');
  const cooldownErr = classifyStreamerPixError({
    code: 'mfa_cooldown',
    status: 403,
    message: 'Aguarde o prazo de segurança após ativar o MFA para alterar o Pix.',
  });
  assert.equal(cooldownErr.kind, 'mfa_cooldown');
  assert.match(cooldownErr.text, /prazo de segurança|MFA/i);

  const passReqErr = classifyStreamerPixError({
    code: 'password_required',
    status: 403,
    message: 'Confirme sua senha atual.',
  });
  assert.equal(passReqErr.kind, 'password_required');
  assert.match(passReqErr.text, /senha atual/i);

  const limited = classifyStreamerPixError({ code: 'rate_limited', status: 429, data: { retry_after: 300 } });
  assert.equal(limited.kind, 'rate_limit');
  assert.equal(limited.retryAfter, 300);

  // Não vaza dados sensíveis em erro inesperado.
  const leaked = classifyStreamerPixError({ status: 400, message: 'sql destination_enc user@example.com 12345678901' });
  assert.equal(leaked.kind, 'error');
  assert.doesNotMatch(leaked.text, /destination_enc|user@example\.com|12345678901/);
});

test('S2b: estados (carregando, erro, sem MFA, sem termos, histórica) e resumo sem falso positivo', async () => {
  const { resolveStreamerPixState, computeStreamerOnlySummary, HISTORICAL_PIX_DATE_LABEL } = await loadHelpers();

  const loadingState = resolveStreamerPixState({ loading: true, data: null, error: null });
  assert.equal(loadingState.status, 'loading');
  assert.equal(loadingState.pill.label, 'Carregando');

  const termsState = resolveStreamerPixState({
    loading: false,
    data: null,
    error: { status: 403, code: 'terms_required' },
  });
  assert.equal(termsState.status, 'terms_required');
  assert.equal(termsState.pill.label, 'Termos pendentes');
  assert.equal(computeStreamerOnlySummary({ pixState: termsState, stripeEnabled: false }).kind, 'warn');

  const errState = resolveStreamerPixState({ loading: false, data: null, error: { status: 500 } });
  assert.equal(errState.status, 'error');
  assert.equal(errState.pill.label, 'Indisponível');
  const errSummary = computeStreamerOnlySummary({ pixState: errState, stripeEnabled: true, stripeStatus: 'active' });
  assert.notEqual(errSummary.kind, 'ok');
  assert.doesNotMatch(errSummary.text, /Tudo pronto|Tudo certo/);

  const historicalNoMfa = resolveStreamerPixState({
    loading: false,
    data: { has_pix: true, pix_masked: '••••45', pix_key_type: 'cpf', updated_at: null },
    error: null,
    mfaEnabled: false,
    mfaVerified: false,
  });
  assert.equal(historicalNoMfa.status, 'ready');
  assert.equal(historicalNoMfa.hasPix, true);
  assert.equal(historicalNoMfa.maskedDisplay, '••••45 (CPF)');
  assert.equal(historicalNoMfa.updatedDateLabel, HISTORICAL_PIX_DATE_LABEL);
  assert.equal(historicalNoMfa.mfaState, 'needs_setup');

  const verifyMfa = resolveStreamerPixState({
    loading: false,
    data: { has_pix: false, pix_masked: null, pix_key_type: null, updated_at: null },
    error: null,
    mfaEnabled: true,
    mfaVerified: false,
  });
  assert.equal(verifyMfa.mfaState, 'needs_verify');
  assert.equal(verifyMfa.pill.label, 'Não cadastrada');
  assert.equal(computeStreamerOnlySummary({ pixState: verifyMfa, stripeEnabled: false }).kind, 'warn');

  const archivedState = resolveStreamerPixState({
    loading: false,
    data: null,
    error: null,
    archived: true,
  });
  assert.equal(archivedState.status, 'unlinked');
  assert.equal(archivedState.pill.label, 'Indisponível');
  assert.equal(computeStreamerOnlySummary({ pixState: archivedState, stripeEnabled: false }).kind, 'warn');

  const readyAll = resolveStreamerPixState({
    loading: false,
    data: { has_pix: true, pix_masked: '••••st', pix_key_type: 'email', updated_at: '2026-12-29T18:31:00Z' },
    error: null,
    mfaEnabled: true,
    mfaVerified: true,
  });
  assert.equal(readyAll.updatedDateLabel, '29/12/2026');
  const okSummary = computeStreamerOnlySummary({ pixState: readyAll, stripeEnabled: true, stripeStatus: 'active' });
  assert.equal(okSummary.kind, 'ok');
  assert.match(okSummary.text, /••••st \(E-mail\)/);
});

test('S2b: interface de MFA reconhece streamer vinculado sem promover a equipe', () => {
  const auth = loadTs('lib/auth.tsx', { 'next/navigation': {}, './api': {} });

  assert.equal(auth.canManageMfa({ roles: ['client'], is_streamer: true }), true);
  assert.equal(auth.canManageMfa({ roles: ['client'] }, true), true);
  assert.equal(auth.canManageMfa({ roles: ['client'] }, false), false);
  // Alinhado ao #882 final na main (a8fd404a, M2): allow_existing=True em verify/disable permite gerenciar MFA já ativo.
  assert.equal(auth.canManageMfa({ roles: ['client'], mfa_enabled: true }, false), true);
  assert.equal(auth.isStaff({ roles: ['client'], is_streamer: true }), false);

  // B5 (parecer-pr-882-B.md): login de streamer com MFA ativo deve redirecionar para /mfa mesmo se /auth/login devolver mfa_required=false.
  assert.equal(auth.shouldPromptMfaAfterLogin(true, null), true);
  assert.equal(auth.shouldPromptMfaAfterLogin(false, { roles: ['client'], mfa_enabled: true, mfa_verified: false }), true);
  assert.equal(auth.shouldPromptMfaAfterLogin(false, { roles: ['client'], mfa_enabled: true, mfa_verified: true }), false);
  assert.equal(auth.shouldPromptMfaAfterLogin(false, { roles: ['client'], mfa_enabled: false, mfa_verified: false }), false);

  const entrarSrc = fs.readFileSync(path.join(__dirname, '../src/app/entrar/page.tsx'), 'utf8');
  assert.match(entrarSrc, /shouldPromptMfaAfterLogin\(/);

  const box = (props) => React.createElement('div', null, props.subtitle, props.children);
  const mfaMocks = {
    'next/navigation': { useRouter: () => ({}), useSearchParams: () => new URLSearchParams('proximo=/streamer#recebimento') },
    '@/lib/auth': { ...auth, useAuth: () => ({ me: { roles: ['client'], is_streamer: true, email_verified: true, mfa_enabled: false }, loading: false }) },
    '@/lib/api': { get: async () => ({ linked: true, status: 'active' }) },
    '@/components/AuthCard': { default: box },
    '@/components/CodeField': { default: box },
    '@/components/DigitCodeField': { default: box },
    '@/components/QrCode': { default: box },
    '@/components/busy/Busy': { BusyButton: ({ busy, busyLabel, children, ...props }) => React.createElement('button', props, children) },
  };
  mfaMocks['@/components/mfa/MfaForm'] = loadTs('components/mfa/MfaForm.tsx', mfaMocks);
  const mfaPage = loadTs('app/mfa/page.tsx', mfaMocks).default;
  const mfaHtml = renderToStaticMarkup(React.createElement(mfaPage));
  assert.match(mfaHtml, /Ativar autenticação em dois fatores/);
  assert.match(mfaHtml, /conta Time de Fora/);

  // /configuracoes mostra a seção MFA quando /streamer/access indica vínculo ativo e oculta se arquivado.
  for (const [status, expected] of [['active', true], ['paused', true], ['archived', false]]) {
    const cfgMocks = {
      'next/link': { default: box },
      '@/lib/auth': { ...auth, useAuth: () => ({ me: { roles: ['client'], email_verified: true, mfa_enabled: false } }) },
      '@/lib/api': {},
      '@/lib/hooks': {
        useApi: (url) => (url === '/streamer/access' ? { data: { linked: true, status } } : {}),
      },
      '@/lib/device': {},
      '@/lib/format': {},
      '@/components/admin/common': { useConfirm: () => [() => {}, null] },
      '@/components/Toaster': {},
      './settings.module.css': { default: {} },
      '@/components/owner/OwnerActionRecovery': {},
      '@/components/busy/Busy': { BusyButton: 'button' },
      '@/components/busy/useActing': { useActing: () => ({ isActing: () => false, act: async () => {} }) },
      '@/components/LimitedScroll': { default: box },
      '@/components/RequireAuth': { default: box },
      '@/components/DigitCodeField': { default: box },
      '@/components/QrCode': { default: box },
      '@/components/ui': Object.fromEntries(
        ['Alert', 'BlockError', 'Empty', 'ErrorBox', 'Field', 'PageHeader', 'Skeleton'].map((n) => [n, box]),
      ),
    };
    const cfgPage = loadTs('app/configuracoes/page.tsx', cfgMocks).default;
    const cfgHtml = renderToStaticMarkup(React.createElement(cfgPage));
    assert.equal(cfgHtml.includes('Autenticação em dois fatores'), expected);
  }
});

test('S2b: StreamerPixPanel renderiza estados (carregando, erro, sem termos, sem MFA, mascarada, histórica, sem senha e dono+streamer)', async () => {
  const streamerPixHelpers = await loadHelpers();
  const bankingConfig = await import('../src/lib/bankingConfig.mjs');
  const stripeOnboarding = await import('../src/lib/stripeOnboarding.mjs');
  const pixHelpers = loadTs('lib/pix.ts');
  const pass = (props) => React.createElement('div', null, props.label, props.children);

  function renderPanel(pixState, { me, pixError = null, isDual = false } = {}) {
    const mocks = {
      'lucide-react': new Proxy({}, { get: () => () => null }),
      'next/link': { default: ({ href, children }) => React.createElement('a', { href }, children) },
      '@/components/busy/Busy': { BusyButton: ({ busy, busyLabel, children, ...props }) => React.createElement('button', props, children) },
      '@/components/busy/useActing': { useActing: () => ({ isActing: () => false, act: async (_k, fn) => fn() }) },
      '@/components/mfa/MfaDialog': { default: () => null },
      '@/components/PayoutSetup.module.css': { default: {} },
      '@/components/Toaster': { toast() {} },
      '@/components/ui': {
        Alert: ({ children }) => React.createElement('div', { 'data-alert': '1' }, children),
        BlockError: ({ what }) => React.createElement('div', null, `Erro ao carregar ${what}`),
        Field: pass,
        Skeleton: () => React.createElement('div', null, 'SKELETON'),
      },
      '@/lib/api': { ApiError: Error, post: async () => ({}), put: async () => ({}) },
      '@/lib/auth': { useAuth: () => ({ me, refresh: async () => {} }) },
      '@/lib/pix': pixHelpers,
      '@/lib/bankingConfig.mjs': bankingConfig,
      '@/lib/streamerPix.mjs': streamerPixHelpers,
      '@/lib/stripeOnboarding.mjs': stripeOnboarding,
      '@/lib/useStreamerAccess': { notifyStreamerAccessChanged() {} },
    };
    const Panel = loadTs('components/streamer/StreamerPixCard.tsx', mocks).default;
    return renderToStaticMarkup(React.createElement(Panel, {
      pixState,
      pixError,
      isDual,
      onAttention() {},
      onReloadPix() {},
      onPixUpdated() {},
    }));
  }

  const baseMe = { email_verified: true, has_password: true, mfa_enabled: true, mfa_verified: true };

  // 1) Carregando
  const htmlLoading = renderPanel(
    streamerPixHelpers.resolveStreamerPixState({ loading: true, data: null, error: null }),
    { me: baseMe },
  );
  assert.match(htmlLoading, /SKELETON/);

  // 2) Erro
  const htmlError = renderPanel(
    streamerPixHelpers.resolveStreamerPixState({ loading: false, data: null, error: { status: 500 } }),
    { me: baseMe, pixError: new Error('fail') },
  );
  assert.match(htmlError, /Erro ao carregar a chave Pix de streamer/);

  // 3) Sem termos
  const htmlTerms = renderPanel(
    streamerPixHelpers.resolveStreamerPixState({ loading: false, data: null, error: null, termsPending: true }),
    { me: baseMe },
  );
  assert.match(htmlTerms, /Aceite os termos atuais do streamer/);
  assert.match(htmlTerms, /href="\/streamer"/);

  // 4) Sem MFA (setup pendente)
  const htmlNoMfa = renderPanel(
    streamerPixHelpers.resolveStreamerPixState({
      loading: false,
      data: { has_pix: false, pix_masked: null, pix_key_type: null, updated_at: null },
      error: null,
      mfaEnabled: false,
      mfaVerified: false,
    }),
    { me: { ...baseMe, mfa_enabled: false, mfa_verified: false } },
  );
  assert.match(htmlNoMfa, /Ativar autenticação em dois fatores/);
  assert.doesNotMatch(htmlNoMfa, /Salvar chave Pix/);

  // 5) Salva mascarada + data sem hora + botão Alterar (sem formulário aberto)
  const htmlSaved = renderPanel(
    streamerPixHelpers.resolveStreamerPixState({
      loading: false,
      data: { has_pix: true, pix_masked: '••••st', pix_key_type: 'email', updated_at: '2026-12-29T18:31:00Z' },
      error: null,
      mfaEnabled: true,
      mfaVerified: true,
    }),
    { me: baseMe },
  );
  assert.match(htmlSaved, /••••st \(E-mail\)/);
  assert.match(htmlSaved, /29\/12\/2026/);
  assert.doesNotMatch(htmlSaved, /18:31|15:31/);
  assert.match(htmlSaved, /aviso de troca vai por e-mail/i);
  assert.match(htmlSaved, /Alterar chave Pix/);
  assert.doesNotMatch(htmlSaved, /Salvar chave Pix/);

  // 6) Chave histórica (updated_at: null) + perfil dono+streamer
  const htmlDualHistorical = renderPanel(
    streamerPixHelpers.resolveStreamerPixState({
      loading: false,
      data: { has_pix: true, pix_masked: '••••45', pix_key_type: 'cpf', updated_at: null },
      error: null,
      mfaEnabled: true,
      mfaVerified: true,
    }),
    { me: baseMe, isDual: true },
  );
  assert.match(htmlDualHistorical, /Data anterior não registrada/);
  assert.match(htmlDualHistorical, /comissões dos seus cupons/);

  // 7) Sem chave ainda + conta sem senha (usa código de confirmação por e-mail)
  const htmlNoPass = renderPanel(
    streamerPixHelpers.resolveStreamerPixState({
      loading: false,
      data: { has_pix: false, pix_masked: null, pix_key_type: null, updated_at: null },
      error: null,
      mfaEnabled: true,
      mfaVerified: true,
    }),
    { me: { ...baseMe, has_password: false } },
  );
  assert.match(htmlNoPass, /Código de confirmação por e-mail/);
  assert.match(htmlNoPass, /Enviar código por e-mail/);
  assert.match(htmlNoPass, /Salvar chave Pix/);
  assert.doesNotMatch(htmlNoPass, /Senha atual/);

  // Contrato de integração nas telas reais
  const stripeOnboardingSrc = fs.readFileSync(path.join(__dirname, '../src/components/StripeOnboarding.tsx'), 'utf8');
  const cardSrc = fs.readFileSync(path.join(__dirname, '../src/components/streamer/StreamerPixCard.tsx'), 'utf8');
  assert.match(stripeOnboardingSrc, /useApi<StreamerPixResponse>\(shouldFetchStreamerPix \? '\/streamer\/pix' : null\)/);
  assert.match(stripeOnboardingSrc, /title=\{STREAMER_PIX_CARD_TITLE\}/);
  assert.match(cardSrc, /put<StreamerPixResponse>\('\/streamer\/pix'/);
  assert.match(cardSrc, /post\('\/streamer\/pix\/confirmation'\)/);
  assert.match(cardSrc, /clearSensitiveInputs\(\)/);
  assert.match(cardSrc, /notifyStreamerAccessChanged\(\)/);
  assert.match(cardSrc, /mfa_cooldown/);
  assert.match(cardSrc, /password_required/);
});

test('S2b: tela admin de repasse (M1/B3/B4/B5) envia expected_pix_updated_at, exibe DD/MM e trata 409 destination_changed com Alert inline fixo', async () => {
  const adminStreamersSrc = fs.readFileSync(path.join(__dirname, '../src/components/admin/Streamers.tsx'), 'utf8');
  assert.match(adminStreamersSrc, /expected_pix_updated_at:\s*streamer\.pix_updated_at/);
  assert.match(adminStreamersSrc, /chave alterada em/);
  assert.match(adminStreamersSrc, /destination_changed/);
  assert.match(adminStreamersSrc, /onDestinationChanged/);
  assert.match(adminStreamersSrc, /A chave Pix mudou\. Confira a chave abaixo\. Se você já fez o Pix para a chave anterior, anote isso nas observações antes de registrar\./);

  // Teste de comportamento do PayoutModal (M1, B3, B4, B5):
  class FakeApiError extends Error {
    constructor(status, code, message = code) {
      super(message);
      this.status = status;
      this.code = code;
    }
  }
  const hooks = [];
  let hookIdx = 0;
  const resetHooks = () => { hookIdx = 0; };
  const fakeReact = {
    useRef: (v) => {
      const i = hookIdx++;
      if (!(i in hooks)) hooks[i] = { current: v };
      return hooks[i];
    },
    useState: (init) => {
      const i = hookIdx++;
      if (!(i in hooks)) hooks[i] = typeof init === 'function' ? init() : init;
      const idx = i;
      return [hooks[idx], (next) => { hooks[idx] = typeof next === 'function' ? next(hooks[idx]) : next; }];
    },
  };
  const jsx = (type, props) => ({ type, props });
  const nodes = (tree, pred) => {
    if (!tree || typeof tree !== 'object') return [];
    if (Array.isArray(tree)) return tree.flatMap((n) => nodes(n, pred));
    return [...(pred(tree) ? [tree] : []), ...nodes(tree.props?.children, pred)];
  };
  const textOf = (tree) => {
    if (tree == null || typeof tree === 'boolean') return '';
    if (typeof tree === 'string' || typeof tree === 'number') return String(tree);
    if (Array.isArray(tree)) return tree.map(textOf).join('');
    return typeof tree === 'object' ? textOf(tree.props?.children) : '';
  };

  const postCalls = [];
  let fail409 = true;
  let reloadShouldSucceed = true;
  let reloadCalls = 0;
  let paidCalls = 0;

  const mod = loadTs('components/admin/Streamers.tsx', {
    react: fakeReact,
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'Fragment' },
    '@/components/DateFilter': { default: 'DateFilter' },
    '@/components/ui': { Alert: 'Alert', Field: 'Field', Modal: 'Modal', Switch: 'Switch' },
    '@/lib/api': {
      ApiError: FakeApiError,
      del: async () => ({}),
      patch: async () => ({}),
      post: async (url, body) => {
        postCalls.push({ url, body });
        if (fail409) throw new FakeApiError(409, 'destination_changed', 'A chave Pix mudou.');
        return { ok: true };
      },
    },
    '@/lib/hooks': { useApi: () => ({}) },
    '@/lib/format': { dateTime: (v) => `DT(${v})`, moneyWithCents: (v) => `R$ ${(v / 100).toFixed(2)}` },
    '@/lib/pix': { maskPix: (t, v) => v, PIX_TYPES: {}, pixApiType: (t) => t, pixError: () => null, pixKeyValue: (t, v) => v, pixTypeFromApi: (t) => t },
    './AdminHeader': { default: 'AdminHeader' },
    './ConsoleCheckModal': { default: 'ConsoleCheckModal' },
    './Coupons': { useNewCoupon: () => ({ form: () => null }) },
    './StreamerApplications': { default: 'StreamerApplications' },
    './StreamerSales': { default: 'StreamerSales' },
    './RejectionReasons': { default: 'RejectionReasons' },
    './Streamers.module.css': { default: {} },
    '@/lib/streamerApplication': { AUDIENCES: [], labelOf: () => '', maskWhatsapp: (v) => v },
    './common': {
      DataTable: 'DataTable',
      DropdownActions: 'DropdownActions',
      MultiSelect: 'MultiSelect',
      need: (ok, message) => { if (!ok) throw new Error(message); },
      nowLocalInput: () => '2026-12-30T10:00',
      useAction: () => ({ busy: false, msg: null, run: async (fn) => { await fn(); } }),
      useAsk: () => [async () => '', null],
      useConfirm: () => [async () => true, null],
    },
    '@/components/busy/Busy': { BusyButton: 'BusyButton' },
  });

  assert.equal(typeof mod.PayoutModal, 'function', 'PayoutModal deve ser exportado para teste comportamental');

  let currentStreamer = {
    id: 'st-1',
    name: 'Maria',
    pix_key: 'antiga@example.com',
    pix_updated_at: '2026-12-20T15:00:00Z',
    available_cents: 5000,
    test_payout: false,
    payout_blocked: false,
  };
  const render = () => {
    resetHooks();
    return mod.PayoutModal({
      streamer: currentStreamer,
      onPaid: () => { paidCalls += 1; },
      onDestinationChanged: async () => {
        reloadCalls += 1;
        if (!reloadShouldSucceed) return false;
        currentStreamer = { ...currentStreamer, pix_key: 'nova@example.com', pix_updated_at: '2026-12-30T03:00:00Z' };
        return true;
      },
      onClose: () => {},
    });
  };

  // 1) Estado inicial: mostra chave alterada em DD/MM e envia expected_pix_updated_at
  let tree = render();
  assert.match(textOf(tree), /chave alterada em 20\/12/);
  let payBtn = nodes(tree, (n) => n.type === 'BusyButton' && textOf(n) === 'Marcar como pago')[0];
  await payBtn.props.onClick();
  assert.equal(postCalls.length, 1);
  assert.equal(postCalls[0].body.expected_pix_updated_at, '2026-12-20T15:00:00Z');
  assert.equal(reloadCalls, 1);

  // 2) Após 409 com recarga OK: Alert inline warn fixo com texto de M1 e nova chave DD/MM
  tree = render();
  const warnAlerts = nodes(tree, (n) => n.type === 'Alert' && n.props?.inline === true && n.props?.kind === 'warn');
  assert.ok(warnAlerts.some((a) => textOf(a).includes('A chave Pix mudou. Confira a chave abaixo. Se você já fez o Pix para a chave anterior, anote isso nas observações antes de registrar.')));
  assert.match(textOf(tree), /nova@example\.com/);
  assert.match(textOf(tree), /chave alterada em 30\/12/);

  // 3) B3: "Recarregar chave atual" NÃO troca idempotency_key
  const keyAfter409 = hooks[0];
  assert.notEqual(keyAfter409, postCalls[0].body.idempotency_key);
  const reloadBtn = nodes(tree, (n) => n.type === 'button' && textOf(n) === 'Recarregar chave atual')[0];
  assert.ok(reloadBtn);
  reloadShouldSucceed = false;
  reloadBtn.props.onClick();
  await new Promise((r) => setImmediate(r));
  assert.equal(hooks[0], keyAfter409, 'Recarregar chave atual não deve trocar idempotency_key');
  // Se a recarga falhar, não afirma que atualizou.
  tree = render();
  assert.match(textOf(tree), /não foi possível recarregar/i);
  assert.doesNotMatch(textOf(tree), /Confira a chave abaixo/);

  // 4) Nova tentativa com sucesso envia o novo expected_pix_updated_at
  fail409 = false;
  payBtn = nodes(tree, (n) => n.type === 'BusyButton' && textOf(n) === 'Marcar como pago')[0];
  await payBtn.props.onClick();
  assert.equal(postCalls.length, 2);
  assert.equal(postCalls[1].body.expected_pix_updated_at, '2026-12-30T03:00:00Z');
  assert.equal(paidCalls, 1);

  // 5) B4: chave removida após 409 desabilita o botão Marcar como pago
  currentStreamer = { ...currentStreamer, pix_key: null, pix_updated_at: null };
  tree = render();
  payBtn = nodes(tree, (n) => n.type === 'BusyButton' && textOf(n) === 'Marcar como pago')[0];
  assert.equal(payBtn.props.disabled, true);
});
