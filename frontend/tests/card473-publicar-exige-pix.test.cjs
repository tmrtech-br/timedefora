const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const jsx = (type, props) => ({ type, props });

function nodes(tree, predicate) {
  if (!tree || typeof tree !== 'object') return [];
  if (Array.isArray(tree)) return tree.flatMap((n) => nodes(n, predicate));
  return [...(predicate(tree) ? [tree] : []), ...nodes(tree.props?.children, predicate)];
}

function textOf(tree) {
  if (tree == null || typeof tree === 'boolean') return '';
  if (typeof tree === 'string' || typeof tree === 'number') return String(tree);
  if (Array.isArray(tree)) return tree.map(textOf).join('');
  if (typeof tree === 'object') return textOf(tree.props?.children);
  return '';
}

function renderOwnerReviewPanel(payoutData) {
  const source = fs.readFileSync(path.join(__dirname, '../src/components/OwnerReviewPanel.tsx'), 'utf8');
  const reviewData = {
    status: 'approved',
    notes: '',
    submitted_at: null,
    reviewed_at: '2026-12-20T10:00:00Z',
    approved_at: '2026-12-20T10:00:00Z',
    is_published: false,
    missing: [],
    pending: {},
    pending_windows: [],
    network: { download_mbps: 120, upload_mbps: 60, latency_ms: 12, tested_at: '2026-12-20T10:00:00Z', min_download_mbps: 50, min_upload_mbps: 15, passed: true },
    detections: { missing: 0, submitted: 0, unsent: 0, approved: 1, total: 1 },
    publication_games: { offered_count: 1, excluded_games: [], blocker: null },
  };
  const diagData = {
    validation: { validated_at: '2026-12-20T10:05:00Z', method: 'remote_play_native' },
    tests: [],
  };
  const context = {
    exports: {},
    require(name) {
      if (name === 'react') return { useEffect() {}, useRef: (v) => ({ current: v }), useState: (v) => [typeof v === 'function' ? v() : v, () => {}] };
      if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx, Fragment: 'Fragment' };
      if (name === 'lucide-react') return new Proxy({}, { get: (_, prop) => String(prop) });
      if (name === '@/components/ui') return { Alert: 'Alert', StatusPill: 'StatusPill', Loading: 'Loading' };
      if (name === '@/components/busy/Busy') return { BusyButton: 'button' };
      if (name === '@/components/admin/common') return { DataTable: 'DataTable', useConfirm: () => [async () => true, null], useAction: () => ({ busy: false, msg: null, run: async (fn) => fn() }) };
      if (name === '@/lib/api') return { post: async () => ({}) };
      if (name === '@/lib/format') return { dateTime: (v) => String(v), duration: (v) => String(v), money: (v) => String(v) };
      if (name === '@/lib/features') return { useFeatures: () => ({ psapp_link_enabled: false }) };
      if (name === '@/lib/ps5Cloud') return { cloudMissingBanner: () => null };
      if (name === '@/lib/hooks') {
        return {
          useApi(url) {
            if (url === '/owner/payout-destination') return { data: payoutData, error: null, loading: false, reload: async () => {} };
            if (url && url.endsWith('/review')) return { data: reviewData, error: null, loading: false, reload: async () => {} };
            if (url && url.endsWith('/diagnostics')) return { data: diagData, error: null, loading: false, reload: async () => {} };
            return { data: null, error: null, loading: false, reload: async () => {} };
          },
        };
      }
      return {};
    },
  };
  vm.runInNewContext(
    ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText,
    context,
  );
  return context.exports.default({ consoleId: 'c1', phase: 'publish', onChange() {} });
}

async function renderPayments(destinationData) {
  const [onboarding, bankingConfig, streamerPix] = await Promise.all([
    import('../src/lib/stripeOnboarding.mjs'),
    import('../src/lib/bankingConfig.mjs'),
    import('../src/lib/streamerPix.mjs'),
  ]);
  const source = fs.readFileSync(path.join(__dirname, '../src/components/StripeOnboarding.tsx'), 'utf8');
  const formSource = fs.readFileSync(path.join(__dirname, '../src/components/owner/PayoutForm.tsx'), 'utf8');
  const context = {
    exports: {},
    require(name) {
      if (name === 'react') return { useEffect() {}, useRef: (v) => ({ current: v }), useState: (v) => [typeof v === 'function' ? v() : v, () => {}] };
      if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx, Fragment: 'Fragment' };
      if (name === 'lucide-react') return new Proxy({}, { get: (_, prop) => String(prop) });
      if (name === '@/components/ui') return { Alert: 'Alert', Field: 'Field' };
      if (name === '@/components/streamer/StreamerPixCard') return { default: 'StreamerPixPanel', PixDetailsBox: 'PixDetailsBox', PixSecurityBox: 'PixSecurityBox' };
      if (name === '@/lib/stripeOnboarding.mjs') return onboarding;
      if (name === '@/lib/bankingConfig.mjs') return bankingConfig;
      if (name === '@/lib/streamerPix.mjs') return streamerPix;
      if (name === './PayoutSetup.module.css') return { default: {} };
      if (name === '@/components/busy/Busy') return { BusyButton: 'button', BusyOverlay: () => null };
      if (name === '@/components/busy/useActing') return { useActing: () => ({ isActing: () => false, act: (_k, fn) => fn() }) };
      if (name === '@/components/admin/common') return { DataTable: 'DataTable', DropdownActions: 'DropdownActions', useAction: () => ({ busy: false, msg: null, run: async (fn) => fn() }) };
      if (name === '@/lib/format') return { dateTime: (v) => String(v), money: (v) => String(v) };
      if (name === '@/lib/features') return { useFeatures: () => ({}) };
      if (name === '@/lib/auth') return { useAuth: () => ({ me: { has_password: true } }) };
      if (name === '@/lib/hooks') {
        return {
          useApi(url) {
            if (url === '/owner/payout-destination') return { data: destinationData, error: null, loading: false, reload: async () => {} };
            return { data: [], error: null, loading: false, reload: async () => {} };
          },
        };
      }
      return {};
    },
  };
  vm.runInNewContext(
    ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
    }).outputText,
    context,
  );
  const formContext = { exports: {}, require: context.require };
  vm.runInNewContext(
    ts.transpileModule(formSource, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText,
    formContext,
  );
  return {
    payments: context.exports.PayoutSetup({ showPix: true }),
    form: formContext.exports.PayoutForm({ onSaved() {} }),
  };
}

test('Publicação bloqueada sem Pix: botão desabilitado, aviso e botão que abre a janela do Pix', () => {
  const tree = renderOwnerReviewPanel(null);
  const publishBtn = nodes(tree, (n) => n.type === 'button' && textOf(n).includes('Publicar para aluguel'))[0];
  assert.ok(publishBtn);
  assert.equal(publishBtn.props.disabled, true);

  // Card 523: o cadastro do Pix abre numa janela, sem sair do cadastro do console.
  const link = nodes(tree, (n) => n.type === 'button' && textOf(n) === 'Cadastrar Pix')[0];
  assert.ok(link, 'deve oferecer o botão Cadastrar Pix');
  assert.match(textOf(link), /Cadastrar Pix/);

  const warn = nodes(tree, (n) => n.type === 'Alert' && n.props?.kind === 'warn')[0];
  assert.ok(warn);
  assert.match(textOf(warn), /Cadastre sua chave Pix para publicar/);

  const checklist = nodes(tree, (n) => Array.isArray(n.props?.items))[0];
  const pixItem = checklist.props.items.find((item) => item.label === 'Chave Pix cadastrada');
  assert.ok(pixItem);
  assert.equal(pixItem.ok, false);
});

test('Conta bancária legada não libera botão Publicar e exibe orientação específica', () => {
  const tree = renderOwnerReviewPanel({ kind: 'bank' });
  const publishBtn = nodes(tree, (n) => n.type === 'button' && textOf(n).includes('Publicar para aluguel'))[0];
  assert.equal(publishBtn.props.disabled, true);
  const warn = nodes(tree, (n) => n.type === 'Alert' && n.props?.kind === 'warn')[0];
  assert.ok(warn);
  assert.match(textOf(warn), /conta bancária cadastrada não libera a publicação/);
});

test('Com chave Pix cadastrada, botão Publicar é liberado e aviso some', () => {
  const tree = renderOwnerReviewPanel({ kind: 'pix' });
  const publishBtn = nodes(tree, (n) => n.type === 'button' && textOf(n).includes('Publicar para aluguel'))[0];
  assert.ok(publishBtn);
  assert.equal(publishBtn.props.disabled, false);

  const pixAlerts = nodes(tree, (n) => n.type === 'Alert' && textOf(n).includes('Cadastre sua chave Pix'));
  assert.equal(pixAlerts.length, 0);

  const checklist = nodes(tree, (n) => Array.isArray(n.props?.items))[0];
  const pixItem = checklist.props.items.find((item) => item.label === 'Chave Pix cadastrada');
  assert.equal(pixItem.ok, true);
});

test('Tela de recebimento retira conta bancária e pede Pix para conta bancária legada ou sem destino', async () => {
  const empty = await renderPayments(null);
  assert.equal(nodes(empty.form, (n) => n.type === 'option' && n.props?.value === 'bank').length, 0);
  assert.equal(nodes(empty.form, (n) => ['bank_code', 'branch', 'account_number', 'account_type', 'holder_document'].includes(n.props?.name)).length, 0);
  const emptyWarn = nodes(empty.payments, (n) => n.type === 'Alert' && n.props?.kind === 'warn')[0];
  assert.ok(emptyWarn);
  assert.match(textOf(emptyWarn), /Nenhuma chave Pix cadastrada/);

  const legacyBank = await renderPayments({ kind: 'bank', masked: 'Banco 001 · ••••-1', updated_at: '2026-11-01T10:00:00Z' });
  const bankWarn = nodes(legacyBank.payments, (n) => n.type === 'Alert' && n.props?.kind === 'warn')[0];
  assert.ok(bankWarn, 'conta bancária legada deve exibir alerta warn pedindo Pix');
  assert.match(textOf(bankWarn), /Cadastre sua chave Pix/);
  assert.match(textOf(bankWarn), /Banco 001/);
  assert.equal(nodes(legacyBank.payments, (n) => n.type === 'Alert' && n.props?.kind === 'ok').length, 0);

  const withPix = await renderPayments({ kind: 'pix', masked: '••••89', updated_at: '2026-12-20T10:00:00Z' });
  const pixOk = nodes(withPix.payments, (n) => n.type === 'Alert' && n.props?.kind === 'ok')[0];
  assert.ok(pixOk);
  assert.match(textOf(pixOk), /Atual: Pix/);
});

test('Página pública alugue-seu-console e status do admin refletem repasse só por Pix preservando destinos legados', () => {
  const landing = fs.readFileSync(path.join(__dirname, '../src/app/alugue-seu-console/page.tsx'), 'utf8');
  assert.doesNotMatch(landing, /conta bancária/i);
  assert.doesNotMatch(landing, /chave Pix ou conta/i);
  assert.match(landing, /obrigatóri[ao] para publicar/i);

  const adminPayouts = fs.readFileSync(path.join(__dirname, '../src/components/admin/OwnerPayouts.tsx'), 'utf8');
  assert.match(adminPayouts, /waiting_destination:\s*'Sem chave Pix cadastrada'/);
  assert.match(adminPayouts, /Banco \{d\.bank_code\}/, 'admin deve continuar exibindo destinos bancários legados para pagamento');
});
