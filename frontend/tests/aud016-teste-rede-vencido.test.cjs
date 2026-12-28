// AUD-016: teste de internet vencido é avisado na aba do teste e na tela de publicação.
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
  return textOf(tree.props?.children);
}

const NETWORK = { download_mbps: 120, upload_mbps: 60, latency_ms: 12, tested_at: '2026-11-01T10:00:00Z',
  min_download_mbps: 50, min_upload_mbps: 15, passed: false, expired: true, max_age_days: 30 };

function load(network, isPublished = false, overrides = {}, suffix = '') {
  const source = fs.readFileSync(path.join(__dirname, '../src/components/OwnerReviewPanel.tsx'), 'utf8');
  const review = { status: 'approved', notes: '', approved_at: '2026-12-20T10:00:00Z', is_published: isPublished, missing: [],
    pending: {}, pending_windows: [], network, detections: { missing: 0, submitted: 0, unsent: 0, approved: 1, total: 1 },
    publication_games: { offered_count: 1, excluded_games: [] } };
  const context = {
    exports: {},
    require(name) {
      if (overrides[name]) return overrides[name];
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
      if (name === '@/lib/hooks') return { useApi(url) {
        const data = url === '/owner/payout-destination' ? { kind: 'pix' } : url && url.endsWith('/review') ? review
          : url && url.endsWith('/diagnostics') ? { validation: { validated_at: '2026-12-20T10:05:00Z' }, tests: [] } : null;
        return { data, error: null, loading: false, reload: async () => {} };
      } };
      return {};
    },
  };
  vm.runInNewContext(
    ts.transpileModule(source + '\nexports.NetworkTest = NetworkTest;' + suffix, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText,
    context,
  );
  return context.exports;
}

const publish = (network, isPublished) => load(network, isPublished).default({ consoleId: 'c1', phase: 'publish', onChange() {} });
const warnings = (tree) => nodes(tree, (n) => n.type === 'Alert' && n.props?.kind === 'warn').map(textOf).join(' | ');

test('Tela de publicação: teste vencido avisa, marca a pendência e bloqueia o botão', () => {
  const tree = publish(NETWORK);
  assert.match(warnings(tree), /Teste de internet vencido.*30 dias/);
  const item = nodes(tree, (n) => Array.isArray(n.props?.items))[0].props.items.find((i) => i.label === 'Internet aprovada');
  assert.equal(item.ok, false);
  assert.match(item.hint, /vencido/);
  assert.equal(nodes(tree, (n) => n.type === 'button' && textOf(n).includes('Publicar para aluguel'))[0].props.disabled, true);
});

test('Tela de publicação: console publicado avisa que segue no ar', () => {
  assert.match(warnings(publish(NETWORK, true)), /Teste de internet vencido.*continua publicado/);
});

test('Aba do teste: mostra "Teste vencido", sem culpar a velocidade da internet', () => {
  const tree = load(NETWORK).NetworkTest({ consoleId: 'c1', network: NETWORK, onSaved() {} });
  assert.equal(textOf(nodes(tree, (n) => n.type === 'span' && String(n.props?.className).startsWith('pill'))[0]), 'Teste vencido');
  assert.match(warnings(tree), /vale por 30 dias.*teste de novo/i);
  assert.doesNotMatch(warnings(tree), /travamentos/);
});

test('Teste dentro do prazo: nenhum aviso de vencimento', () => {
  const fresh = { ...NETWORK, passed: true, expired: false };
  assert.doesNotMatch(warnings(publish(fresh)), /vencido/);
  assert.doesNotMatch(warnings(load(fresh).NetworkTest({ consoleId: 'c1', network: fresh, onSaved() {} })), /vencido/);
});

function registrationMenu(network, startAt) {
  const source = fs.readFileSync(path.join(__dirname, '../src/components/owner/OwnerRegistration.tsx'), 'utf8');
  const review = { status: 'approved', missing: [], network, setup: {} };
  const mocks = {
    react: { useEffect() {}, useRef: (v) => ({ current: v }), useState: (v) => [typeof v === 'function' ? v() : v, () => {}] },
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'Fragment' },
    '@/lib/features': { useFeaturesState: () => ({ data: {}, loading: false }) },
    '@/lib/hooks': { useApi: () => ({ data: review, reload: async () => {} }) },
    '@/components/busy/useActing': { useActing: () => ({ isActing: () => false, act: (_k, fn) => fn() }) },
    './registrationDraft': { DraftFieldsContext: { Provider: 'Provider' } },
  };
  const context = { exports: {}, require: (name) => mocks[name] ?? new Proxy({}, { get: (_, prop) => String(prop) }) };
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText, context);
  const tree = context.exports.default({ initial: { id: 'c', name: 'Console', platform_code: 'PS5' }, startAt, records: [], accounts: [],
    draftKey: 'draft', reload() {}, reloadAccounts() {}, onSave() {} });
  const items = nodes(tree, (n) => n.type === 'ConsoleEditLayout')[0].props.menu.props.items;
  return Object.fromEntries(items.map((item) => [item.title, item]));
}

test('Cadastro: teste só vencido não tranca o teste de conexão nem tira o "concluído" da internet', () => {
  const menu = registrationMenu(NETWORK, 9);
  assert.equal(menu['Teste de conexão com o console'].disabled, false);
  assert.equal(menu['Teste de internet'].done, true);
});

test('Cadastro: internet sem teste ou abaixo do mínimo continua trancando o teste de conexão', () => {
  for (const network of [
    { ...NETWORK, expired: false, tested_at: null, download_mbps: null, upload_mbps: null },
    { ...NETWORK, expired: false, upload_mbps: 5 },
    { ...NETWORK, expired: true, upload_mbps: 5 },
  ]) {
    const menu = registrationMenu(network, 9);
    assert.equal(menu['Teste de conexão com o console'].disabled, true);
    assert.equal(menu['Teste de internet'].done, false);
  }
});

test('Aba do teste: se salvar o novo teste falhar, continua "Teste vencido" e mostra o erro', async () => {
  const slots = [];
  let cursor = 0;
  const hooks = {
    useEffect() {},
    useRef: (v) => (slots[cursor++] ??= { current: v }),
    useState: (v) => {
      const i = cursor++;
      if (!(i in slots)) slots[i] = v;
      return [slots[i], (next) => { slots[i] = typeof next === 'function' ? next(slots[i]) : next; }];
    },
  };
  const panel = load(NETWORK, false, {
    react: hooks,
    '@/lib/api': { post: async () => { throw new Error('Servidor indisponível'); } },
    // As medições são funções do próprio componente: trocadas aqui para não usar rede.
  }, '\nmeasureLatency = async () => 10; measureDownload = async () => 200; measureUpload = async () => 100;');
  const render = () => { cursor = 0; return panel.NetworkTest({ consoleId: 'c1', network: NETWORK, onSaved() {} }); };
  nodes(render(), (n) => n.type === 'button')[0].props.onClick();
  await new Promise((resolve) => setImmediate(resolve));
  const tree = render();
  assert.equal(textOf(nodes(tree, (n) => n.type === 'span' && String(n.props?.className).startsWith('pill'))[0]), 'Teste vencido');
  assert.match(textOf(nodes(tree, (n) => n.type === 'Alert' && n.props?.kind === 'error')[0]), /Não foi possível salvar o teste de internet|Servidor indisponível/);
});

async function takeDown(network, label) {
  const asked = [];
  const posted = [];
  const panel = load(network, true, {
    '@/components/admin/common': { DataTable: 'DataTable', useAction: () => ({ busy: false, msg: null, run: async (fn) => fn() }),
      useConfirm: () => [async (options) => { asked.push(options); return false; }, null] },
    '@/lib/api': { post: async (url) => { posted.push(url); return {}; } },
  });
  const tree = panel.default({ consoleId: 'c1', phase: 'publish', onChange() {} });
  nodes(tree, (n) => n.type === 'button' && textOf(n).trim() === label)[0].props.onClick();
  await new Promise((resolve) => setImmediate(resolve));
  return { asked, posted };
}

test('"Tirar do ar" com teste vencido pede confirmação avisando que só volta depois de novo teste', async () => {
  const { asked, posted } = await takeDown(NETWORK, 'Tirar do ar');
  assert.equal(asked.length, 1);
  assert.match(asked[0].message, /vencido.*novo teste/);
  assert.deepEqual(posted, []);                       // recusou a confirmação: nada acontece
  const fresh = await takeDown({ ...NETWORK, passed: true, expired: false }, 'Tirar do ar');
  assert.equal(fresh.asked.length, 0);
  assert.deepEqual(fresh.posted, ['/owner/consoles/c1/unpublish']);
});
