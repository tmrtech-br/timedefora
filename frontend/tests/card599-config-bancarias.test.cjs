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
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  const context = {
    exports: {},
    crypto: globalThis.crypto,
    Intl,
    Date,
    URL,
    require: (name) => (name in mocks ? mocks[name] : require(name)),
  };
  vm.runInNewContext(code, context);
  return context.exports;
}

async function loadBankingConfig() {
  return import('../src/lib/bankingConfig.mjs');
}

test('Card 599: títulos dos cartões Pix, comparação pelo servidor (same_as_owner_pix) e resumo no cartão fechado', async () => {
  const {
    OWNER_PIX_CARD_TITLE,
    STREAMER_PIX_CARD_TITLE,
    SAME_PIX_BADGE_LABEL,
    USE_SAME_PIX_BUTTON_LABEL,
    resolvePixComparison,
    formatClosedOwnerPixSummary,
    formatClosedStreamerPixSummary,
  } = await loadBankingConfig();

  assert.equal(OWNER_PIX_CARD_TITLE, 'Pix para receber aluguel (proprietário)');
  assert.equal(STREAMER_PIX_CARD_TITLE, 'Pix para receber comissões de cupons (streamer)');
  assert.equal(SAME_PIX_BADGE_LABEL, 'Mesma chave do aluguel');
  assert.equal(USE_SAME_PIX_BUTTON_LABEL, 'Usar a mesma chave Pix para os dois');

  // Nunca compara máscaras: decide exclusivamente pelo booleano do servidor (same_as_owner_pix).
  assert.equal(typeof (await loadBankingConfig()).comparePixMasked, 'undefined');
  assert.equal(resolvePixComparison(true), 'same');
  assert.equal(resolvePixComparison(false), 'different');
  assert.equal(resolvePixComparison(null), 'unknown');
  assert.equal(resolvePixComparison(undefined), 'unknown');

  assert.equal(formatClosedOwnerPixSummary({ kind: 'pix', masked: '••••09' }), 'Chave: ••••09');
  assert.equal(formatClosedOwnerPixSummary({ kind: 'bank', masked: 'Banco 001' }), null);
  assert.equal(formatClosedOwnerPixSummary(null), null);

  assert.equal(
    formatClosedStreamerPixSummary({ hasPix: true, maskedDisplay: '••••45 (CPF)', sameAsOwner: false }),
    'Chave: ••••45 (CPF)',
  );
  assert.equal(
    formatClosedStreamerPixSummary({ hasPix: true, maskedDisplay: '••••om (E-mail)', sameAsOwner: false }),
    'Chave: ••••om (E-mail)',
  );
  assert.equal(
    formatClosedStreamerPixSummary({ hasPix: true, maskedDisplay: '••••09 (CPF)', sameAsOwner: true }),
    '••••09 (CPF) · Mesma chave do aluguel',
  );
  assert.equal(
    formatClosedStreamerPixSummary({ hasPix: false, maskedDisplay: null, sameAsOwner: false }),
    null,
  );
});

test('Card 599: aviso informativo não bloqueante segue same_as_owner_pix (true, false, null) sem comparar máscaras', async () => {
  const { computeDifferentDestinationsNotice } = await loadBankingConfig();

  // Dual com chaves diferentes (inclusive colisão de máscara ••••om vs ••••om com same_as_owner_pix=false!)
  const dualCollisionFalse = computeDifferentDestinationsNotice({
    showPix: true,
    isDual: true,
    ownerPixMasked: '••••om',
    streamerPixMasked: '••••om',
    sameAsOwnerPix: false,
    stripeEnabled: false,
    stripeStatus: null,
    stripeBank: null,
  });
  assert.ok(dualCollisionFalse);
  assert.match(dualCollisionFalse, /chaves Pix diferentes/i);
  assert.match(dualCollisionFalse, /cada recebimento usa o seu próprio destino/i);

  // Dual com same_as_owner_pix=null ("não foi possível comparar"): aviso neutro, nunca afirma igualdade.
  const dualUnknownNoStripe = computeDifferentDestinationsNotice({
    showPix: true,
    isDual: true,
    ownerPixMasked: '••••om',
    streamerPixMasked: '••••om',
    sameAsOwnerPix: null,
    stripeEnabled: false,
    stripeStatus: null,
    stripeBank: null,
  });
  assert.ok(dualUnknownNoStripe);
  assert.match(dualUnknownNoStripe, /Cada recebimento usa o seu próprio destino/);
  assert.doesNotMatch(dualUnknownNoStripe, /Mesma chave|usada para aluguel e cupons|chaves Pix diferentes/i);

  const dualUnknownWithStripe = computeDifferentDestinationsNotice({
    showPix: true,
    isDual: true,
    ownerPixMasked: '••••09',
    streamerPixMasked: '••••09',
    sameAsOwnerPix: null,
    stripeEnabled: true,
    stripeStatus: 'active',
    stripeBank: { name: 'Banco de Teste', last4: '6789' },
  });
  assert.ok(dualUnknownWithStripe);
  assert.match(dualUnknownWithStripe, /Cada recebimento usa o seu próprio destino/);
  assert.match(dualUnknownWithStripe, /Banco de Teste, final \*\*\*\*6789/);
  assert.doesNotMatch(dualUnknownWithStripe, /usada para aluguel e cupons/i);

  // Dual com chaves Pix diferentes + banco Stripe carregado
  const dualAllThree = computeDifferentDestinationsNotice({
    showPix: true,
    isDual: true,
    ownerPixMasked: '••••09',
    streamerPixMasked: '••••45',
    sameAsOwnerPix: false,
    stripeEnabled: true,
    stripeStatus: 'active',
    stripeBank: { name: 'Banco de Teste', last4: '6789' },
  });
  assert.ok(dualAllThree);
  assert.match(dualAllThree, /••••09/);
  assert.match(dualAllThree, /••••45/);
  assert.match(dualAllThree, /Banco de Teste, final \*\*\*\*6789/);
  assert.match(dualAllThree, /cada recebimento usa o seu próprio destino/i);

  // Dual com mesma chave confirmada pelo servidor (true) e sem Stripe -> sem aviso de destinos diferentes
  const dualSameNoStripe = computeDifferentDestinationsNotice({
    showPix: true,
    isDual: true,
    ownerPixMasked: '••••09',
    streamerPixMasked: '••••09',
    sameAsOwnerPix: true,
    stripeEnabled: false,
    stripeStatus: null,
    stripeBank: null,
  });
  assert.equal(dualSameNoStripe, null);

  // Dual com mesma chave confirmada pelo servidor (true) + Stripe ativo -> informa que Pix e banco do Stripe são independentes
  const dualSameWithStripe = computeDifferentDestinationsNotice({
    showPix: true,
    isDual: true,
    ownerPixMasked: '••••09',
    streamerPixMasked: '••••09',
    sameAsOwnerPix: true,
    stripeEnabled: true,
    stripeStatus: 'active',
    stripeBank: null,
  });
  assert.ok(dualSameWithStripe);
  assert.match(dualSameWithStripe, /••••09/);
  assert.match(dualSameWithStripe, /Stripe/i);
  assert.match(dualSameWithStripe, /cada recebimento usa o seu próprio destino/i);

  // Proprietário puro com Pix e Stripe inativo -> sem aviso
  assert.equal(
    computeDifferentDestinationsNotice({
      showPix: true,
      isDual: false,
      ownerPixMasked: '••••09',
      streamerPixMasked: null,
      sameAsOwnerPix: null,
      stripeEnabled: true,
      stripeStatus: 'pending',
      stripeBank: null,
    }),
    null,
  );

  // Proprietário puro com Pix e Stripe ativo -> aviso informativo
  const ownerWithStripe = computeDifferentDestinationsNotice({
    showPix: true,
    isDual: false,
    ownerPixMasked: '••••09',
    streamerPixMasked: null,
    sameAsOwnerPix: null,
    stripeEnabled: true,
    stripeStatus: 'active',
    stripeBank: { name: 'Banco de Teste', last4: '6789' },
  });
  assert.ok(ownerWithStripe);
  assert.match(ownerWithStripe, /••••09/);
  assert.match(ownerWithStripe, /Banco de Teste, final \*\*\*\*6789/);

  // Streamer puro com Pix e Stripe ativo -> aviso informativo
  const streamerWithStripe = computeDifferentDestinationsNotice({
    showPix: false,
    isDual: false,
    ownerPixMasked: null,
    streamerPixMasked: '••••45',
    sameAsOwnerPix: null,
    stripeEnabled: true,
    stripeStatus: 'active',
    stripeBank: null,
  });
  assert.ok(streamerWithStripe);
  assert.match(streamerWithStripe, /••••45/);
  assert.match(streamerWithStripe, /Stripe/i);
});

test('Card 599: Dados do cadastro no Stripe montam os 7 itens em ordem com ícone próprio', async () => {
  const { buildStripeAccountDetailRows } = await loadBankingConfig();
  const fmt = (iso) => `DT(${iso})`;

  const rows = buildStripeAccountDetailRows(
    {
      has_account: true,
      status: 'active',
      name: 'Pessoa de Teste',
      email: 'pe***@exemplo.com',
      created_at: '2026-12-20T12:00:00Z',
      activated_at: '2026-12-22T12:00:00Z',
      bank: { name: 'Banco de Teste', last4: '6789' },
      next_payout_at: '2027-01-04T13:00:00Z',
      stripe_failed: false,
    },
    fmt,
  );

  assert.deepEqual(
    rows.map((r) => r.label),
    [
      'Nome',
      'E-mail',
      'Situação',
      'Conta criada em',
      'Conta ativa desde',
      'Banco',
      'Próximo repasse previsto',
    ],
  );
  assert.deepEqual(
    rows.map((r) => r.icon),
    ['user', 'mail', 'status', 'created', 'activated', 'bank', 'next_payout'],
  );
  assert.equal(rows[2].value, 'Ativa');
  assert.equal(rows[5].value, 'Banco de Teste, final ****6789');
  assert.equal(rows[6].value, 'DT(2027-01-04T13:00:00Z)');

  // Com falha do Stripe omitindo campos ausentes, mantém Situação e Próximo repasse previsto.
  const partial = buildStripeAccountDetailRows(
    {
      has_account: true,
      status: 'pending',
      name: null,
      email: null,
      created_at: null,
      activated_at: null,
      bank: null,
      next_payout_at: '2027-01-04T13:00:00Z',
      stripe_failed: true,
    },
    fmt,
  );
  assert.deepEqual(partial.map((r) => r.label), ['Situação', 'Próximo repasse previsto']);
  assert.equal(partial[0].value, 'Pendente');
  assert.equal(partial[1].value, 'Depois que a conta ficar ativa');
});

test('Card 599: payload e erros do fluxo de mesma chave Pix para proprietário', async () => {
  const { buildOwnerPixPayload, classifyOwnerPixError } = await loadBankingConfig();

  const withPass = buildOwnerPixPayload({
    pixType: 'phone',
    pixKey: '(85) 99999-1234',
    hasPassword: true,
    currentPassword: 'segredo',
  });
  assert.deepEqual(withPass, {
    kind: 'pix',
    pix_key_type: 'phone',
    pix_key: '+5585999991234',
    current_password: 'segredo',
  });

  const withCode = buildOwnerPixPayload({
    pixType: 'random',
    pixKey: '123e4567-e89b-12d3-a456-426614174000',
    hasPassword: false,
    confirmationCode: '1234-5678',
  });
  assert.deepEqual(withCode, {
    kind: 'pix',
    pix_key_type: 'evp',
    pix_key: '123e4567-e89b-12d3-a456-426614174000',
    confirmation_code: '12345678',
  });

  assert.equal(classifyOwnerPixError({ code: 'invalid_password', status: 403 }).kind, 'auth');
  assert.equal(classifyOwnerPixError({ code: 'invalid_confirmation', status: 403 }).kind, 'auth');
  assert.equal(classifyOwnerPixError({ code: 'rate_limited', status: 429, data: { retry_after: 120 } }).retryAfter, 120);

  // M1 / B3: termos do proprietário pendentes e 4xx seguros preservam o motivo real do servidor.
  const ownerTermsErr = classifyOwnerPixError({
    code: 'owner_terms_outdated',
    status: 403,
    message: 'Aceite a versão vigente dos termos do proprietário para continuar.',
  });
  assert.equal(ownerTermsErr.kind, 'terms');
  assert.equal(ownerTermsErr.resync, true);
  assert.match(ownerTermsErr.text, /termos do proprietário/i);

  const safe403 = classifyOwnerPixError({
    code: 'csrf_failed',
    status: 403,
    detail: 'Sessão expirada. Recarregue a página.',
  });
  assert.equal(safe403.kind, 'error');
  assert.equal(safe403.text, 'Sessão expirada. Recarregue a página.');

  // B2: falha de rede / 5xx marca resync=true e nunca vaza dados sensíveis.
  const netErr = classifyOwnerPixError({ code: 'network', status: 0 });
  assert.equal(netErr.resync, true);
  const leaked = classifyOwnerPixError({ status: 500, message: 'sql secret 12345678901' });
  assert.equal(leaked.resync, true);
  assert.doesNotMatch(leaked.text, /sql|12345678901/i);
  const leaked400 = classifyOwnerPixError({ status: 400, message: '<b>erro</b> user@example.com 12345678901' });
  assert.doesNotMatch(leaked400.text, /<b>|user@example\.com|12345678901/i);
});

test('Card 599: renderização de PayoutSetup para proprietário puro, duplo (diferentes/iguais) e streamer puro', async () => {
  const bankingConfig = await loadBankingConfig();
  const streamerPixHelpers = await import('../src/lib/streamerPix.mjs');
  const stripeOnboarding = await import('../src/lib/stripeOnboarding.mjs');
  const pixHelpers = loadTs('lib/pix.ts');

  const IconStub = (name) => (props) =>
    React.createElement('svg', { 'data-icon': name, 'aria-hidden': props['aria-hidden'] });

  function renderPayoutSetup({
    props,
    me,
    ownerDest = null,
    streamerPix = null,
    stripe = { enabled: false, status: null },
    details = null,
  }) {
    const commonMocks = {
      'lucide-react': new Proxy({}, { get: (_, name) => IconStub(String(name)) }),
      'next/link': { __esModule: true, default: ({ href, children, ...rest }) => React.createElement('a', { href, ...rest }, children) },
      '@/components/busy/Busy': { BusyButton: ({ busy, busyLabel, children, ...rest }) => React.createElement('button', rest, children) },
      '@/components/busy/useActing': { useActing: () => ({ isActing: () => false, act: async (_k, fn) => fn() }) },
      '@/components/DigitCodeField': { __esModule: true, default: () => null },
      '@/components/mfa/MfaDialog': { __esModule: true, default: () => null },
      '@/components/owner/PayoutForm': { PayoutForm: () => React.createElement('div', null, 'PAYOUT_FORM') },
      '@/components/PayoutSetup.module.css': { __esModule: true, default: new Proxy({}, { get: (_, k) => String(k) }) },
      './PayoutSetup.module.css': { __esModule: true, default: new Proxy({}, { get: (_, k) => String(k) }) },
      '@/components/Toaster': { toast() {} },
      '@/components/ui': {
        Alert: ({ kind, children }) => React.createElement('div', { 'data-alert-kind': kind }, children),
        BlockError: ({ what }) => React.createElement('div', null, `Erro ${what}`),
        Field: ({ label, children }) => React.createElement('label', null, label, children),
        ModalShell: ({ title, children }) => React.createElement('dialog', { 'aria-label': title }, children),
        Skeleton: () => React.createElement('div', null, 'SKELETON'),
      },
      '@/lib/api': { api: async () => ({}), ApiError: Error, post: async () => ({}), put: async () => ({}) },
      '@/lib/auth': { useAuth: () => ({ me, refresh: async () => {} }) },
      '@/lib/features': { useFeatures: () => ({}) },
      '@/lib/format': { dateTime: (v) => `DT(${v})` },
      '@/lib/hooks': {
        useApi: (url) => {
          if (url === '/owner/payout-destination') return { data: ownerDest, error: null, loading: false, reload: async () => {}, setData() {} };
          if (url === '/streamer/pix') return { data: streamerPix, error: null, loading: false, reload: async () => {}, setData() {} };
          if (url === '/me/stripe-account') return { data: stripe, error: null, loading: false, reload: async () => {}, setData() {} };
          if (url === '/me/stripe-account/details') return { data: details, error: null, loading: false, reload: async () => {}, setData() {} };
          return { data: null, error: null, loading: false, reload: async () => {}, setData() {} };
        },
      },
      '@/lib/pix': pixHelpers,
      '@/lib/bankingConfig.mjs': bankingConfig,
      '@/lib/streamerPix.mjs': streamerPixHelpers,
      '@/lib/stripeOnboarding.mjs': stripeOnboarding,
      '@/lib/useStreamerAccess': { notifyStreamerAccessChanged() {} },
    };

    commonMocks['@/components/streamer/StreamerPixCard'] = { __esModule: true, ...loadTs('components/streamer/StreamerPixCard.tsx', commonMocks) };
    commonMocks['@/components/SamePixDialog'] = { __esModule: true, ...loadTs('components/SamePixDialog.tsx', commonMocks) };
    const mod = loadTs('components/StripeOnboarding.tsx', commonMocks);
    return renderToStaticMarkup(React.createElement(mod.PayoutSetup, props));
  }

  const baseMe = { email_verified: true, has_password: true, mfa_enabled: true, mfa_verified: true };

  // 1) Proprietário puro: vê título novo do aluguel + chave mascarada fechada; NÃO vê cartão streamer nem botão mesma chave.
  const ownerOnlyHtml = renderPayoutSetup({
    props: { showPix: true, profile: 'owner' },
    me: baseMe,
    ownerDest: { kind: 'pix', masked: '••••09', updated_at: '2026-12-20T12:00:00Z' },
    stripe: { enabled: false, status: null },
  });
  assert.match(ownerOnlyHtml, /Pix para receber aluguel \(proprietário\)/);
  assert.match(ownerOnlyHtml, /Chave: ••••09/);
  assert.doesNotMatch(ownerOnlyHtml, /Pix para receber comissões de cupons \(streamer\)/);
  assert.doesNotMatch(ownerOnlyHtml, /Usar a mesma chave Pix para os dois/);

  // 2) Dual com chaves diferentes (same_as_owner_pix=false): vê os dois títulos, ambas mascaradas fechadas, aviso informativo e botão acima do 1º cartão Pix.
  const dualDiffHtml = renderPayoutSetup({
    props: { showPix: true, profile: 'dual' },
    me: baseMe,
    ownerDest: { kind: 'pix', masked: '••••09', updated_at: '2026-12-20T12:00:00Z' },
    streamerPix: { has_pix: true, pix_masked: '••••45', pix_key_type: 'cpf', updated_at: '2026-12-29T18:31:00Z', same_as_owner_pix: false },
    stripe: { enabled: true, status: 'active' },
  });
  assert.match(dualDiffHtml, /Pix para receber aluguel \(proprietário\)/);
  assert.match(dualDiffHtml, /Pix para receber comissões de cupons \(streamer\)/);
  assert.match(dualDiffHtml, /Chave: ••••09/);
  assert.match(dualDiffHtml, /Chave: ••••45 \(CPF\)/);
  assert.doesNotMatch(dualDiffHtml, /Mesma chave do aluguel/);
  assert.match(dualDiffHtml, /<button type="button" class="btn"><svg data-icon="Link2" aria-hidden="true"><\/svg>Usar a mesma chave Pix para os dois<\/button>/);
  assert.ok(
    dualDiffHtml.indexOf('Usar a mesma chave Pix para os dois') < dualDiffHtml.indexOf('Pix para receber aluguel (proprietário)'),
    'botão "Usar a mesma chave Pix para os dois" deve ficar acima do primeiro cartão Pix',
  );
  assert.match(dualDiffHtml, /cada recebimento usa o seu próprio destino/i);

  // 2b) Colisão de máscara (••••om vs ••••om) com same_as_owner_pix=false NÃO mostra "Mesma chave do aluguel" e exibe aviso de chaves diferentes.
  const dualCollisionHtml = renderPayoutSetup({
    props: { showPix: true, profile: 'dual' },
    me: baseMe,
    ownerDest: { kind: 'pix', masked: '••••om', updated_at: '2026-12-20T12:00:00Z' },
    streamerPix: { has_pix: true, pix_masked: '••••om', pix_key_type: 'email', updated_at: '2026-12-29T18:31:00Z', same_as_owner_pix: false },
    stripe: { enabled: false, status: null },
  });
  assert.doesNotMatch(dualCollisionHtml, /Mesma chave do aluguel/);
  assert.match(dualCollisionHtml, /chaves Pix diferentes/i);

  // 2c) same_as_owner_pix=null ("não foi possível comparar") mesmo com máscaras iguais -> sem indicador e com aviso neutro.
  const dualNullHtml = renderPayoutSetup({
    props: { showPix: true, profile: 'dual' },
    me: baseMe,
    ownerDest: { kind: 'pix', masked: '••••om', updated_at: '2026-12-20T12:00:00Z' },
    streamerPix: { has_pix: true, pix_masked: '••••om', pix_key_type: 'email', updated_at: '2026-12-29T18:31:00Z', same_as_owner_pix: null },
    stripe: { enabled: false, status: null },
  });
  assert.doesNotMatch(dualNullHtml, /Mesma chave do aluguel/);
  assert.match(dualNullHtml, /Cada recebimento usa o seu próprio destino/);
  assert.doesNotMatch(dualNullHtml, /chaves Pix diferentes/i);

  // 3) Dual com chaves iguais confirmadas pelo servidor (same_as_owner_pix=true): cartão streamer fechado mostra "Mesma chave do aluguel"; sem Stripe não mostra aviso de destinos diferentes.
  const dualSameHtml = renderPayoutSetup({
    props: { showPix: true, profile: 'dual' },
    me: baseMe,
    ownerDest: { kind: 'pix', masked: '••••09', updated_at: '2026-12-20T12:00:00Z' },
    streamerPix: { has_pix: true, pix_masked: '••••09', pix_key_type: 'cpf', updated_at: '2026-12-29T18:31:00Z', same_as_owner_pix: true },
    stripe: { enabled: false, status: null },
  });
  assert.match(dualSameHtml, /••••09 \(CPF\) · Mesma chave do aluguel/);
  assert.doesNotMatch(dualSameHtml, /cada recebimento usa o seu próprio destino/i);

  // 4) Streamer puro: vê título novo de cupons + chave mascarada; não vê aluguel nem botão mesma chave.
  const streamerOnlyHtml = renderPayoutSetup({
    props: { showPix: false, profile: 'streamer' },
    me: baseMe,
    streamerPix: { has_pix: true, pix_masked: '••••st', pix_key_type: 'email', updated_at: '2026-12-29T18:31:00Z' },
    stripe: { enabled: false, status: null },
  });
  assert.match(streamerOnlyHtml, /Pix para receber comissões de cupons \(streamer\)/);
  assert.match(streamerOnlyHtml, /Chave: ••••st \(E-mail\)/);
  assert.doesNotMatch(streamerOnlyHtml, /Pix para receber aluguel \(proprietário\)/);
  assert.doesNotMatch(streamerOnlyHtml, /Usar a mesma chave Pix para os dois/);

  // 4b) Dual com termos de proprietário pendentes (B3): não oferece o botão de mesma chave e orienta aceitar termos.
  const dualOwnerTermsPendingHtml = renderPayoutSetup({
    props: { showPix: true, profile: 'dual', ownerTermsPending: true },
    me: baseMe,
    ownerDest: { kind: 'pix', masked: '••••09', updated_at: '2026-12-20T12:00:00Z' },
    streamerPix: { has_pix: true, pix_masked: '••••45', pix_key_type: 'cpf', updated_at: '2026-12-29T18:31:00Z' },
    stripe: { enabled: false, status: null },
  });
  assert.doesNotMatch(dualOwnerTermsPendingHtml, /Usar a mesma chave Pix para os dois/);
  assert.match(dualOwnerTermsPendingHtml, /Aceite a versão vigente dos termos do proprietário/);
  assert.match(dualOwnerTermsPendingHtml, /href="\/proprietario\/termos"/);

  // Card 617: streamer puro, restrita. Sem faixa do Passo 1 nem aviso de repasses; textos longos recolhidos.
  const streamer617 = (status, details) => renderPayoutSetup({
    props: { showPix: false, profile: 'streamer', renew: true },
    me: baseMe,
    streamerPix: { has_pix: true, pix_masked: '••••33', pix_key_type: 'cpf', updated_at: '2026-12-29T18:31:00Z' },
    stripe: { enabled: true, status },
    details,
  });
  const account = {
    has_account: true, status: 'restricted', name: 'Pessoa de Teste', email: 'pe***@exemplo.com',
    created_at: '2026-12-20T12:00:00Z', activated_at: null, bank: { name: 'Banco de Teste', last4: '6789' },
    next_payout_at: '2027-01-04T13:00:00Z', stripe_failed: false,
  };
  const restritaHtml = streamer617('restricted', account);
  assert.doesNotMatch(restritaHtml, /Passo 1 concluído/);
  assert.doesNotMatch(restritaHtml, /Seus repasses ficam no fim do/);
  assert.match(restritaHtml, /Situação da conta <span class="pill amber">Restrita<\/span>/);
  assert.match(restritaHtml, /<dd class="detailValue"><span class="pill amber">Restrita<\/span><\/dd>/);
  assert.equal((restritaHtml.match(/<details class="acc">/g) || []).length, 2, 'repasse e requisitos começam fechados');
  assert.match(restritaHtml, /Atualizar situação<\/button><button[^>]*>Completar cadastro no Stripe<\/button><\/div>/);

  const semContaHtml = streamer617('pending', { ...account, has_account: false });
  assert.match(semContaHtml, /Ainda não há cadastro no Stripe/);
  assert.doesNotMatch(semContaHtml, /Passo 1 concluído/);
  assert.doesNotMatch(semContaHtml, /Atualizar situação/);

  const ativaHtml = streamer617('active', { ...account, status: 'active' });
  assert.doesNotMatch(ativaHtml, /Tudo pronto/);
  assert.match(ativaHtml, /<span class="pill green">Ativa<\/span>/);
  assert.equal((ativaHtml.match(/<details class="acc">/g) || []).length, 1, 'ativa não tem Requisitos');
  assert.doesNotMatch(ativaHtml, /Completar cadastro no Stripe/);
  assert.ok(
    ativaHtml.indexOf('destinos independentes') > ativaHtml.indexOf('Extrato Stripe de teste'),
    'aviso de destinos independentes fica no fim da tela',
  );

  // Card 689: layout único de Pix (proprietário puro, duplo e streamer) + mensagens limpas.
  assert.doesNotMatch(dualDiffHtml, /Tudo pronto: chave Pix ativa/);
  assert.doesNotMatch(dualDiffHtml, /Para publicar, mantenha uma chave Pix válida/);
  assert.doesNotMatch(dualDiffHtml, /Seus repasses ficam no fim do/);
  assert.doesNotMatch(dualDiffHtml, /Ir para o Resumo/);
  assert.doesNotMatch(dualDiffHtml, /pixMeta/);
  assert.ok(
    dualDiffHtml.indexOf('Você usa destinos diferentes') > dualDiffHtml.indexOf('Extrato Stripe de teste'),
    'aviso de destinos diferentes no perfil duplo deve ficar no fim da tela, depois dos cards',
  );
  assert.equal(
    (dualDiffHtml.match(/Segurança da chave Pix/g) || []).length,
    2,
    'aluguel e cupons devem compartilhar o mesmo layout de card Pix no perfil duplo',
  );
  assert.equal(
    (dualDiffHtml.match(/Alterar chave Pix/g) || []).length,
    2,
    'aluguel e cupons com chave cadastrada devem mostrar o botão Alterar chave Pix com formulário recolhido',
  );
  assert.equal(
    (dualDiffHtml.match(/box details detailsWide/g) || []).length,
    2,
    'aluguel e cupons devem usar o mesmo bloco de metadados com ícones',
  );

  // Proprietário puro com Pix + Stripe ativo: mesmo layout do card Pix de cupons, sem mensagens removidas e aviso no fim.
  const ownerActiveHtml = renderPayoutSetup({
    props: { showPix: true, profile: 'owner' },
    me: baseMe,
    ownerDest: { kind: 'pix', masked: '••••33', updated_at: '2026-12-20T12:00:00Z' },
    stripe: { enabled: true, status: 'active' },
  });
  assert.doesNotMatch(ownerActiveHtml, /Tudo pronto: chave Pix ativa/);
  assert.doesNotMatch(ownerActiveHtml, /Para publicar, mantenha uma chave Pix válida/);
  assert.doesNotMatch(ownerActiveHtml, /Seus repasses ficam no fim do/);
  assert.match(ownerActiveHtml, /box details detailsWide/);
  assert.match(ownerActiveHtml, /Segurança da chave Pix/);
  assert.match(ownerActiveHtml, /Repasse por Pix/);
  assert.match(ownerActiveHtml, /aria-label="Regra de repasse"/);
  assert.match(ownerActiveHtml, /Chave Pix sempre obrigatória/);
  assert.match(ownerActiveHtml, /Alterar chave Pix/);
  assert.match(ownerActiveHtml, /20\/12\/2026/);
  assert.ok(
    ownerActiveHtml.indexOf('destinos independentes') > ownerActiveHtml.indexOf('Extrato Stripe de teste'),
    'aviso de destinos independentes no proprietário puro deve ficar no fim da tela, depois dos cards',
  );

  // 5) Dados do cadastro no Stripe aberto (via renew/returned ou Stripe aberto): 7 linhas próprias com ícone em cada linha.
  const stripeOpenHtml = renderPayoutSetup({
    props: { showPix: true, profile: 'owner', renew: true },
    me: baseMe,
    ownerDest: { kind: 'pix', masked: '••••09', updated_at: '2026-12-20T12:00:00Z' },
    stripe: { enabled: true, status: 'active' },
    details: {
      has_account: true,
      status: 'active',
      name: 'Pessoa de Teste',
      email: 'pe***@exemplo.com',
      created_at: '2026-12-20T12:00:00Z',
      activated_at: '2026-12-22T12:00:00Z',
      bank: { name: 'Banco de Teste', last4: '6789' },
      next_payout_at: '2027-01-04T13:00:00Z',
      stripe_failed: false,
    },
  });
  const stripeDetailsMatch = stripeOpenHtml.match(/<dl aria-label="Dados do cadastro no Stripe">[\s\S]*?<\/dl>/);
  assert.ok(stripeDetailsMatch, 'deve renderizar a lista Dados do cadastro no Stripe');
  const stripeDetailsHtml = stripeDetailsMatch[0];
  for (const label of ['Nome', 'E-mail', 'Situação', 'Conta criada em', 'Conta ativa desde', 'Banco', 'Próximo repasse previsto']) {
    assert.ok(stripeDetailsHtml.includes(label), `deve exibir linha ${label}`);
  }
  const detailRows = stripeDetailsHtml.match(/class="detailRow"/g) || [];
  assert.equal(detailRows.length, 7, 'os 7 dados do Stripe devem aparecer em 7 linhas próprias');
  const detailIcons = stripeDetailsHtml.match(/data-icon="(?:User|Mail|BadgeCheck|CalendarPlus|CalendarCheck|Landmark|Clock)"/g) || [];
  assert.equal(detailIcons.length, 7, 'cada um dos 7 dados do Stripe deve ter um ícone na frente');
});

test('Card 599: SamePixDialog respeita MFA (bloqueado vs pronto) e fluxo senha/código', async () => {
  const bankingConfig = await loadBankingConfig();
  const streamerPixHelpers = await import('../src/lib/streamerPix.mjs');
  const stripeOnboarding = await import('../src/lib/stripeOnboarding.mjs');
  const pixHelpers = loadTs('lib/pix.ts');

  function renderDialog({ mfaState, hasPassword = true }) {
    const mocks = {
      'lucide-react': new Proxy({}, { get: () => () => null }),
      'next/link': { __esModule: true, default: ({ href, children, ...rest }) => React.createElement('a', { href, ...rest }, children) },
      '@/components/busy/Busy': { BusyButton: ({ busy, busyLabel, children, ...rest }) => React.createElement('button', rest, children) },
      '@/components/busy/useActing': { useActing: () => ({ isActing: () => false, act: async (_k, fn) => fn() }) },
      '@/components/mfa/MfaDialog': { __esModule: true, default: () => null },
      '@/components/PayoutSetup.module.css': { __esModule: true, default: {} },
      '@/components/Toaster': { toast() {} },
      '@/components/ui': {
        Alert: ({ kind, children }) => React.createElement('div', { 'data-alert-kind': kind }, children),
        Field: ({ label, children }) => React.createElement('label', null, label, children),
        ModalShell: ({ title, children }) => React.createElement('dialog', { 'aria-label': title }, children),
      },
      '@/lib/api': { ApiError: Error, post: async () => ({}), put: async () => ({}) },
      '@/lib/auth': { useAuth: () => ({ me: { has_password: hasPassword, mfa_enabled: mfaState !== 'needs_setup', mfa_verified: mfaState === 'ready' }, refresh: async () => {} }) },
      '@/lib/pix': pixHelpers,
      '@/lib/bankingConfig.mjs': bankingConfig,
      '@/lib/streamerPix.mjs': streamerPixHelpers,
      '@/lib/stripeOnboarding.mjs': stripeOnboarding,
      '@/lib/useStreamerAccess': { notifyStreamerAccessChanged() {} },
    };
    const Dialog = loadTs('components/SamePixDialog.tsx', mocks).default;
    return renderToStaticMarkup(React.createElement(Dialog, {
      mfaState,
      onClose() {},
      onOwnerSaved() {},
      onStreamerSaved() {},
    }));
  }

  const needsSetupHtml = renderDialog({ mfaState: 'needs_setup' });
  assert.match(needsSetupHtml, /Ativar autenticação em dois fatores/);
  assert.doesNotMatch(needsSetupHtml, /Salvar nos dois cadastros/);

  const needsVerifyHtml = renderDialog({ mfaState: 'needs_verify' });
  assert.match(needsVerifyHtml, /Confirmar segundo fator/);
  assert.doesNotMatch(needsVerifyHtml, /Salvar nos dois cadastros/);

  const readyPassHtml = renderDialog({ mfaState: 'ready', hasPassword: true });
  assert.match(readyPassHtml, /Tipo de chave Pix/);
  assert.match(readyPassHtml, /Chave Pix/);
  assert.match(readyPassHtml, /Senha atual/);
  assert.match(readyPassHtml, /Salvar nos dois cadastros/);

  const readyNoPassHtml = renderDialog({ mfaState: 'ready', hasPassword: false });
  assert.match(readyNoPassHtml, /Código por e-mail/);
  assert.match(readyNoPassHtml, /Enviar código/);
  assert.doesNotMatch(readyNoPassHtml, /Senha atual/);
});

test('Card 599 (itens 2 e 3): falha parcial, ressincronização nos dois catch (5xx/rede), retry só do aluguel e aviso ao fechar após passo 1', async () => {
  const bankingConfig = await loadBankingConfig();
  const streamerPixHelpers = await import('../src/lib/streamerPix.mjs');
  const stripeOnboarding = await import('../src/lib/stripeOnboarding.mjs');
  const pixHelpers = loadTs('lib/pix.ts');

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

  function createHarness({ hasPassword = true, putHandler }) {
    const hooks = [];
    let hookIdx = 0;
    const resetHooks = () => { hookIdx = 0; };
    const fakeReact = {
      useEffect() {},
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

    const calls = { put: [], reloadOwner: 0, reloadStreamer: 0, streamerSaved: [], toasts: [], closed: 0 };
    const mocks = {
      react: fakeReact,
      'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'Fragment' },
      'lucide-react': new Proxy({}, { get: () => () => null }),
      'next/link': { __esModule: true, default: 'Link' },
      '@/components/busy/Busy': { BusyButton: 'BusyButton' },
      '@/components/busy/useActing': { useActing: () => ({ isActing: () => false, act: async (_k, fn) => fn() }) },
      '@/components/mfa/MfaDialog': { __esModule: true, default: 'MfaDialog' },
      '@/components/PayoutSetup.module.css': { __esModule: true, default: {} },
      '@/components/Toaster': { toast: (kind, text) => calls.toasts.push({ kind, text }) },
      '@/components/ui': { Alert: 'Alert', Field: 'Field', ModalShell: 'ModalShell' },
      '@/lib/api': {
        ApiError: Error,
        post: async () => ({}),
        put: async (url, body) => {
          calls.put.push({ url, body });
          return putHandler(url, body);
        },
      },
      '@/lib/auth': { useAuth: () => ({ me: { has_password: hasPassword, mfa_enabled: true, mfa_verified: true }, refresh: async () => {} }) },
      '@/lib/pix': pixHelpers,
      '@/lib/bankingConfig.mjs': bankingConfig,
      '@/lib/streamerPix.mjs': streamerPixHelpers,
      '@/lib/stripeOnboarding.mjs': stripeOnboarding,
      '@/lib/useStreamerAccess': { notifyStreamerAccessChanged() {} },
    };

    const Dialog = loadTs('components/SamePixDialog.tsx', mocks).default;
    const render = (extraProps = {}) => {
      resetHooks();
      return Dialog({
        mfaState: 'ready',
        onClose: () => { calls.closed += 1; },
        onOwnerSaved: () => { calls.reloadOwner += 1; },
        onStreamerSaved: (next) => { calls.streamerSaved.push(next); },
        onReloadStreamer: () => { calls.reloadStreamer += 1; },
        ...extraProps,
      });
    };
    return { render, calls };
  }

  // Cenário 1 (M1 + B2 + B3): streamer salva, proprietário recusa com owner_terms_outdated;
  // mostra motivo real + link de termos + ressincroniza ambos; retry executa só o proprietário.
  let ownerShouldFail = true;
  const h1 = createHarness({
    hasPassword: true,
    putHandler: async (url) => {
      if (url === '/streamer/pix') {
        return { has_pix: true, pix_masked: '••••om', pix_key_type: 'email', updated_at: '2026-12-30T05:00:00Z' };
      }
      if (url === '/owner/payout-destination' && ownerShouldFail) {
        const err = new Error('Aceite a versão vigente dos termos do proprietário.');
        err.status = 403;
        err.code = 'owner_terms_outdated';
        throw err;
      }
      return { kind: 'pix', masked: '••••om', updated_at: '2026-12-30T05:00:00Z' };
    },
  });

  let tree = h1.render();
  nodes(tree, (n) => n.type === 'select')[0].props.onChange({ target: { value: 'email' } });
  tree = h1.render();
  nodes(tree, (n) => n.type === 'input' && n.props?.name === 'same_pix_key')[0].props.onChange({ target: { value: 'maria@exemplo.com' } });
  nodes(tree, (n) => n.type === 'input' && n.props?.name === 'same_pix_current_password')[0].props.onChange({ target: { value: 'Senha123' } });
  tree = h1.render();

  const flush = () => new Promise((r) => setImmediate(r));

  nodes(tree, (n) => n.type === 'form')[0].props.onSubmit({ preventDefault() {}, stopPropagation() {} });
  await flush();
  assert.deepEqual(h1.calls.put.map((c) => c.url), ['/streamer/pix', '/owner/payout-destination']);
  assert.equal(h1.calls.reloadOwner, 1, 'deve ressincronizar proprietário após recusa');
  assert.equal(h1.calls.reloadStreamer, 1, 'deve ressincronizar streamer após recusa');

  tree = h1.render();
  const alertText = textOf(nodes(tree, (n) => n.type === 'Alert' && n.props?.kind === 'warn')[0]);
  assert.match(alertText, /Salvo em Pix de cupons \(streamer\)/);
  assert.match(alertText, /Não foi salvo em Pix do aluguel \(proprietário\)/);
  assert.match(alertText, /versão vigente dos termos do proprietário/);
  const termsLink = nodes(tree, (n) => n.type === 'Link' && n.props?.href === '/proprietario/termos');
  assert.equal(termsLink.length, 1, 'deve oferecer link para aceitar termos do proprietário');
  assert.equal(nodes(tree, (n) => n.type === 'input' && n.props?.name === 'same_pix_key')[0].props.disabled, true);
  assert.match(textOf(nodes(tree, (n) => n.type === 'BusyButton' && n.props?.type === 'submit')[0]), /Tentar novamente no aluguel/);

  // Nova tentativa após aceitar termos: chama APENAS /owner/payout-destination!
  ownerShouldFail = false;
  nodes(tree, (n) => n.type === 'form')[0].props.onSubmit({ preventDefault() {}, stopPropagation() {} });
  await flush();
  assert.deepEqual(h1.calls.put.map((c) => c.url), ['/streamer/pix', '/owner/payout-destination', '/owner/payout-destination']);
  assert.equal(h1.calls.closed, 1);

  // Cenário 2 (B2): falha 500/rede no passo 1 (streamer) ressincroniza os dois cartões e não chama proprietário.
  const h2 = createHarness({
    hasPassword: true,
    putHandler: async () => {
      const err = new Error('network');
      err.status = 502;
      throw err;
    },
  });
  tree = h2.render();
  nodes(tree, (n) => n.type === 'select')[0].props.onChange({ target: { value: 'email' } });
  tree = h2.render();
  nodes(tree, (n) => n.type === 'input' && n.props?.name === 'same_pix_key')[0].props.onChange({ target: { value: 'maria@exemplo.com' } });
  nodes(tree, (n) => n.type === 'input' && n.props?.name === 'same_pix_current_password')[0].props.onChange({ target: { value: 'Senha123' } });
  tree = h2.render();
  nodes(tree, (n) => n.type === 'form')[0].props.onSubmit({ preventDefault() {}, stopPropagation() {} });
  await flush();
  assert.deepEqual(h2.calls.put.map((c) => c.url), ['/streamer/pix']);
  assert.equal(h2.calls.reloadOwner, 1);
  assert.equal(h2.calls.reloadStreamer, 1);

  // Cenário 3 (Parecer A B2): conta sem senha fecha após passo 1/2 -> avisa claramente que só cupons mudou e ressincroniza.
  const h3 = createHarness({
    hasPassword: false,
    putHandler: async () => ({ has_pix: true, pix_masked: '••••om', pix_key_type: 'email', updated_at: '2026-12-30T05:00:00Z' }),
  });
  tree = h3.render();
  nodes(tree, (n) => n.type === 'select')[0].props.onChange({ target: { value: 'email' } });
  tree = h3.render();
  nodes(tree, (n) => n.type === 'input' && n.props?.name === 'same_pix_key')[0].props.onChange({ target: { value: 'maria@exemplo.com' } });
  nodes(tree, (n) => n.type === 'input' && n.props?.name === 'same_pix_confirmation_code')[0].props.onChange({ target: { value: '12345678' } });
  tree = h3.render();
  nodes(tree, (n) => n.type === 'form')[0].props.onSubmit({ preventDefault() {}, stopPropagation() {} });
  await flush();
  assert.deepEqual(h3.calls.put.map((c) => c.url), ['/streamer/pix']);
  tree = h3.render();
  const cancelBtn = nodes(tree, (n) => n.type === 'button' && textOf(n) === 'Cancelar')[0];
  cancelBtn.props.onClick();
  assert.ok(h3.calls.toasts.some((t) => t.kind === 'warn' && /Apenas a chave Pix de cupons.*não foi alterada/i.test(t.text)));
  assert.equal(h3.calls.reloadOwner, 1);
  assert.equal(h3.calls.reloadStreamer, 1);
});

test('Card 599 (delta): SamePixDialog permanece montado quando a recarga pós-erro falha por rede/5xx', async () => {
  const bankingConfig = await loadBankingConfig();
  assert.equal(typeof bankingConfig.shouldRenderSamePixDialog, 'function');

  // Aberto e sem erro -> montado.
  assert.equal(
    bankingConfig.shouldRenderSamePixDialog({
      showPix: true,
      isDual: true,
      readOnly: false,
      samePixOpen: true,
      hasStreamerPixState: true,
    }),
    true,
  );
  // Mesmo quando pixError=true ou streamerPixState.status='error' após falha de recarga 5xx/rede,
  // enquanto samePixOpen=true o diálogo NÃO desmonta.
  assert.equal(
    bankingConfig.shouldRenderSamePixDialog({
      showPix: true,
      isDual: true,
      readOnly: false,
      samePixOpen: true,
      hasStreamerPixState: true,
    }),
    true,
  );
  assert.equal(
    bankingConfig.shouldRenderSamePixDialog({
      showPix: true,
      isDual: true,
      readOnly: false,
      samePixOpen: false,
      hasStreamerPixState: true,
    }),
    false,
  );
  assert.equal(
    bankingConfig.shouldRenderSamePixDialog({
      showPix: true,
      isDual: false,
      readOnly: false,
      samePixOpen: true,
      hasStreamerPixState: true,
    }),
    false,
  );

  // Contrato em StripeOnboarding.tsx: montagem do SamePixDialog não pode depender de canUseSamePix (que cai quando reload falha).
  const onboardingSrc = fs.readFileSync(path.join(__dirname, '../src/components/StripeOnboarding.tsx'), 'utf8');
  assert.doesNotMatch(onboardingSrc, /canUseSamePix\s*&&\s*samePixOpen/);
  assert.match(onboardingSrc, /shouldRenderSamePixDialog\(/);

  // Prova comportamental em PayoutSetup: com diálogo aberto, se ambos os reloads falharem com 502,
  // o botão de abrir some (canUseSamePix=false), mas SamePixDialog continua montado.
  const streamerPixHelpers = await import('../src/lib/streamerPix.mjs');
  const stripeOnboarding = await import('../src/lib/stripeOnboarding.mjs');
  const jsx = (type, props) => ({ type, props });
  const nodes = (tree, pred) => {
    if (!tree || typeof tree !== 'object') return [];
    if (Array.isArray(tree)) return tree.flatMap((n) => nodes(n, pred));
    return [...(pred(tree) ? [tree] : []), ...nodes(tree.props?.children, pred)];
  };
  const hooks = [];
  let hookIdx = 0;
  const fakeReact = {
    useEffect() {},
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
  let ownerApiState = { data: { kind: 'pix', masked: '••••09', updated_at: '2026-12-20T12:00:00Z' }, error: null, loading: false, reload: async () => {}, setData() {} };
  let streamerApiState = { data: { has_pix: true, pix_masked: '••••45', pix_key_type: 'cpf', updated_at: '2026-12-25T12:00:00Z', same_as_owner_pix: false }, error: null, loading: false, reload: async () => {}, setData() {} };

  const payoutMod = loadTs('components/StripeOnboarding.tsx', {
    react: fakeReact,
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'Fragment' },
    'lucide-react': new Proxy({}, { get: (_, k) => String(k) }),
    'next/link': { __esModule: true, default: 'Link' },
    '@/components/busy/Busy': { BusyButton: 'BusyButton' },
    '@/components/DigitCodeField': { __esModule: true, default: 'DigitCodeField' },
    '@/components/owner/PayoutForm': { PayoutForm: 'PayoutForm' },
    '@/components/SamePixDialog': { __esModule: true, default: 'SamePixDialogStub' },
    '@/components/streamer/StreamerPixCard': { __esModule: true, default: 'StreamerPixPanelStub' },
    '@/components/Toaster': { toast() {} },
    '@/components/ui': { Alert: 'Alert', BlockError: 'BlockError', ModalShell: 'ModalShell', Skeleton: 'Skeleton' },
    '@/lib/api': { api: async () => ({}), ApiError: Error, post: async () => ({}) },
    '@/lib/auth': { useAuth: () => ({ me: { email_verified: true, has_password: true, mfa_enabled: true, mfa_verified: true } }) },
    '@/lib/features': { useFeatures: () => ({}) },
    '@/lib/format': { dateTime: (v) => String(v) },
    '@/lib/hooks': {
      useApi: (url) => {
        if (url === '/owner/payout-destination') return ownerApiState;
        if (url === '/streamer/pix') return streamerApiState;
        if (url === '/me/stripe-account') return { data: { enabled: false, status: null }, error: null, loading: false, reload: async () => {}, setData() {} };
        return { data: null, error: null, loading: false, reload: async () => {}, setData() {} };
      },
    },
    '@/lib/bankingConfig.mjs': bankingConfig,
    '@/lib/streamerPix.mjs': streamerPixHelpers,
    '@/lib/stripeOnboarding.mjs': stripeOnboarding,
    '@/lib/useStreamerAccess': { notifyStreamerAccessChanged() {} },
    './PayoutSetup.module.css': { __esModule: true, default: {} },
  });

  const renderPayout = () => {
    hookIdx = 0;
    return payoutMod.PayoutSetup({ showPix: true, profile: 'dual' });
  };

  // 1) Abre o diálogo clicando no botão "Usar a mesma chave Pix para os dois".
  let tree = renderPayout();
  const openBtn = nodes(tree, (n) => n.type === 'button' && JSON.stringify(n.props?.children).includes('Usar a mesma chave Pix para os dois'))[0];
  assert.ok(openBtn, 'botão deve estar visível no estado saudável');
  openBtn.props.onClick();

  tree = renderPayout();
  assert.equal(nodes(tree, (n) => n.type === 'SamePixDialogStub').length, 1, 'diálogo montado após clique');

  // 2) Simula falha 502/rede na recarga dos dois GETs após falha parcial.
  ownerApiState = { ...ownerApiState, error: Object.assign(new Error('502'), { status: 502 }) };
  streamerApiState = { ...streamerApiState, error: Object.assign(new Error('502'), { status: 502 }) };

  tree = renderPayout();
  assert.equal(
    nodes(tree, (n) => n.type === 'SamePixDialogStub').length,
    1,
    'SamePixDialog deve continuar montado mesmo quando ambos os reloads falham com 502/rede',
  );
});
