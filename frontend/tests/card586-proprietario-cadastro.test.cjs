const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const jsx = (type, props) => ({ type, props });
const runtime = { jsx, jsxs: jsx, Fragment: 'Fragment' };

function transpile(file) {
  return ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
}

function load(file, imports = {}, globals = {}) {
  const empty = new Proxy({ __esModule: true, default: 'Component' }, { get: (obj, key) => obj[key] ?? key });
  const context = {
    exports: {}, Set, Map, URL, URLSearchParams, AbortController, Promise, Date,
    ...globals,
    require: (name) => (name in imports ? imports[name] : name === 'react/jsx-runtime' ? runtime : empty),
  };
  vm.runInNewContext(transpile(file), context);
  return context.exports;
}

function nodes(tree, predicate = () => true) {
  if (Array.isArray(tree)) return tree.flatMap((n) => nodes(n, predicate));
  if (!tree || typeof tree !== 'object') return [];
  return [...(predicate(tree) ? [tree] : []), ...nodes(tree.props?.children, predicate)];
}

function textOf(tree) {
  if (tree == null || typeof tree === 'boolean') return '';
  if (typeof tree === 'string' || typeof tree === 'number') return String(tree);
  if (Array.isArray(tree)) return tree.map(textOf).join('');
  if (typeof tree === 'object') return textOf(tree.props?.children);
  return '';
}

function makeReact() {
  const states = [];
  const refs = [];
  const effects = [];
  let sIdx = 0;
  let rIdx = 0;
  return {
    reset() { sIdx = 0; rIdx = 0; },
    flushEffects() {
      const list = effects.splice(0);
      for (const fn of list) fn();
    },
    api: {
      useState(initial) {
        const i = sIdx++;
        if (!(i in states)) states[i] = typeof initial === 'function' ? initial() : initial;
        return [states[i], (v) => { states[i] = typeof v === 'function' ? v(states[i]) : v; }];
      },
      useRef(initial) {
        const i = rIdx++;
        if (!(i in refs)) refs[i] = { current: initial };
        return refs[i];
      },
      useEffect(fn) { effects.push(fn); },
      useCallback(fn) { return fn; },
      useMemo(fn) { return fn(); },
      useId: () => 'id-586',
    },
  };
}

function loadRealUseActing(reactApi) {
  return load('components/busy/useActing.ts', { react: reactApi });
}

test('Item 1: botão "Novo cadastro" em Contas PSN (OwnerPsn) usa estilo primário roxo', () => {
  const hooks = makeReact();
  const realCommon = load('components/admin/common.tsx', {
    react: hooks.api,
    '@/components/busy/Busy': { BusyOverlay: () => null, BusyButton: 'BusyButton' },
  });
  const { default: OwnerPsn } = load('components/owner/OwnerPsn.tsx', {
    react: hooks.api,
    '@/components/admin/common': {
      ...realCommon,
      DataTable: () => null,
      DropdownActions: () => null,
      useAction: () => ({ busy: false, msg: null, run: async (fn) => fn() }),
      useConfirm: () => [async () => true, null],
      useDelete: () => ({ remove: () => {}, dialog: null }),
    },
    '@/components/busy/Busy': { BusyButton: 'BusyButton', BusyOverlay: () => null },
    '@/lib/features': { useFeatures: () => ({ psapp_link_enabled: true }) },
    './registrationDraft': { useDraftValue: (_k, initial) => [initial, () => {}] },
    './step2': { appLinkBlockReason: () => '' },
  });
  const tree = OwnerPsn({
    consoles: [{ id: 'c1', code: 'PS5-1', name: 'PS5', platform_code: 'PS5', review_status: 'draft' }],
    accounts: [],
    reloadAccounts() {},
    reloadConsoles() {},
    selected: 'c1',
    setSelected() {},
    wizard: true,
  });
  const newRecords = nodes(tree, (n) => n.type === realCommon.NewRecord);
  assert.equal(newRecords.length, 1);
  assert.equal(newRecords[0].props.primary, true, 'NewRecord em OwnerPsn deve passar primary para renderizar btn primary roxo');
  hooks.reset();
  const rendered = realCommon.NewRecord(newRecords[0].props);
  const btn = nodes(rendered, (n) => n.type === 'button' && textOf(n).includes('Novo cadastro'))[0];
  assert.ok(btn);
  assert.match(btn.props.className, /\bbtn primary\b/);
});

test('Item 2A: verificação de senha em PsAppLinkWizard usa useActing e bloqueia clique duplo no mesmo frame', async () => {
  const hooks = makeReact();
  const useActingMod = loadRealUseActing(hooks.api);
  let startCalls = 0;
  let releaseStart;
  const startPromise = new Promise((resolve) => { releaseStart = resolve; });
  const { default: PsAppLinkWizard } = load('components/PsAppLinkWizard.tsx', {
    react: hooks.api,
    '@/components/busy/Busy': { BusyButton: 'BusyButton', BusyOverlay: 'BusyOverlay' },
    '@/components/busy/useActing': useActingMod,
    '@/components/useKeepOpen': { useKeepOpen: () => ({ current: null }) },
    '@/components/ui': { Alert: 'Alert', Field: 'Field', Modal: 'Modal', Switch: 'Switch' },
    '@/components/Toaster': { toast() {} },
    '@/components/owner/OwnerActionRecovery': { OwnerActionRecovery: 'OwnerActionRecovery' },
    '@/components/LinkVideoGuide': { default: 'LinkVideoGuide' },
    './PsAppLinkWizard.module.css': {},
    '@/lib/api': {
      ApiError: class extends Error {},
      api: async () => ({ revision: 1, notice: { version: 'v1', text: 't', hash: 'h' } }),
      post: async (url) => {
        if (url.endsWith('/app-link/start')) {
          startCalls += 1;
          await startPromise;
          return { authorization: 'tok' };
        }
        return { account_id: '1', online_id: 'dono', revision: 1, identity_proof: 'p', notice: { version: 'v1', text: 't', hash: 'h' } };
      },
    },
  });

  // Modo revoke chega direto na tela com campo de senha e submit.
  const render = () => { hooks.reset(); return PsAppLinkWizard({ base: '/owner/psn-accounts/a1', accountLabel: 'Conta', mode: 'revoke', onClose() {}, onChanged() {} }); };
  let tree = render();
  const pwInput = nodes(tree, (n) => n.type === 'input' && n.props?.type === 'password')[0];
  pwInput.props.onChange({ target: { value: 'SenhaForte123' } });
  tree = render();
  const form = nodes(tree, (n) => n.type === 'form')[0];
  form.props.onSubmit({ preventDefault() {} });
  form.props.onSubmit({ preventDefault() {} });
  await Promise.resolve();
  assert.equal(startCalls, 1, 'dois envios no mesmo frame não podem disparar 2 verificações de senha');
  tree = render();
  const overlay = nodes(tree, (n) => n.type === 'BusyOverlay')[0];
  assert.equal(overlay.props.active, true);
  assert.match(overlay.props.message, /senha/i);
  releaseStart();
});

test('Item 2A: PayoutForm (verificação de senha ao salvar Pix) usa useActing e bloqueia envio duplo', async () => {
  const hooks = makeReact();
  const useActingMod = loadRealUseActing(hooks.api);
  let putCalls = 0;
  let releasePut;
  const putPromise = new Promise((resolve) => { releasePut = resolve; });
  const { PayoutForm } = load('components/owner/PayoutForm.tsx', {
    react: hooks.api,
    '@/components/busy/Busy': { BusyButton: 'BusyButton' },
    '@/components/busy/useActing': useActingMod,
    '@/components/ui': { Field: 'Field' },
    '@/components/admin/common': { useAction: () => ({ busy: false, msg: null, run: (fn) => Promise.resolve().then(fn) }) },
    '@/lib/auth': { useAuth: () => ({ me: { has_password: true } }) },
    '@/lib/api': {
      ApiError: class extends Error {},
      put: async () => { putCalls += 1; await putPromise; },
      post: async () => {},
    },
  }, { FormData: class { constructor(form) { return Object.entries(form.values); } } });

  const render = () => { hooks.reset(); return PayoutForm({ onSaved() {} }); };
  const tree = render();
  const event = { preventDefault() {}, stopPropagation() {}, currentTarget: { values: { pix_key: '12345678909', current_password: 'abc' }, reset() {} } };
  tree.props.onSubmit(event);
  tree.props.onSubmit(event);
  await Promise.resolve();
  assert.equal(putCalls, 1, 'dois submits no mesmo frame em PayoutForm não podem enviar 2 PUTs');
  releasePut();
});

test('Item 2B: Jogos vinculados (OwnerGames) exibe Loading enquanto carrega e bloqueia clique duplo em Adicionar período', async () => {
  const hooks = makeReact();
  const useActingMod = loadRealUseActing(hooks.api);
  let gamesState = { data: null, loading: true, error: null, reload: async () => {} };
  let postCalls = 0;
  let releasePost;
  const postPromise = new Promise((resolve) => { releasePost = resolve; });

  const { default: OwnerGames } = load('components/owner/OwnerGames.tsx', {
    react: hooks.api,
    '@/components/busy/Busy': { BusyButton: 'BusyButton' },
    '@/components/busy/useActing': useActingMod,
    '@/components/ui': { Alert: 'Alert', ErrorBox: 'ErrorBox', Field: 'Field', Loading: 'Loading', Modal: 'Modal', StatusPill: 'StatusPill' },
    '@/lib/hooks': { useApi: () => gamesState },
    '@/lib/detectionRefresh': { useDetectionRefresh() {} },
    '@/lib/bookingDuration.mjs': { MINIMUM_DURATION_MESSAGE: 'min', validBookingMinutes: () => true },
    '@/lib/api': { post: async () => { postCalls += 1; await postPromise; return { id: 'w1' }; }, patch: async () => {}, put: async () => {}, api: async () => ({}) },
    '@/components/admin/common': {
      DataTable: () => null, DropdownActions: 'DropdownActions', fromLocalInput: (v) => v,
      NewRecord: () => null, useAction: () => ({ busy: false, msg: null, run: (fn) => Promise.resolve().then(fn) }),
      useDelete: () => ({ remove: () => {}, dialog: null }),
    },
    '@/components/admin/Games': { EMPTY_GAME: { title: '' }, GameRegistrationFields: () => null, gameRegistrationBody: (v) => v },
    '@/components/admin/DateTimeField': { default: 'DateTimeField', isLocalDateTime: () => true },
    './shared': { ConsolePicker: () => null },
    './registrationDraft': { useDraftValue: (k, initial) => [k === 'gameWindow' ? { game_id: 'g1', starts_at: '2026-12-28T10:00', ends_at: '2026-12-29T10:00' } : initial, () => {}] },
    './InstalledGames': { default: 'InstalledGames', inventoryExpired: () => false },
    './ConsoleStateGuide': { resetDetectGuideAck() {} },
  });

  const props = {
    consoles: [{ id: 'c1', code: 'PS5-1', name: 'PS5', platform_code: 'PS5', review_status: 'draft' }],
    selected: 'c1', setSelected() {}, onReviewChange() {}, wizard: true,
  };

  hooks.reset();
  const loadingTree = OwnerGames(props);
  assert.ok(nodes(loadingTree, (n) => n.type === 'Loading').length >= 1, 'OwnerGames deve exibir Loading enquanto carrega jogos vinculados');

  gamesState = {
    data: { games: [], assignments: [], drafts: [], owned_games: [{ id: 'g1', title: 'Astro Bot', status: 'published' }] },
    loading: false, error: null, reload: async () => {},
  };
  hooks.reset();
  const loadedTree = OwnerGames(props);
  const windowForm = nodes(loadedTree, (n) => n.type === 'form' && String(n.props?.className).includes('owner-window-form'))[0];
  assert.ok(windowForm);
  windowForm.props.onSubmit({ preventDefault() {} });
  windowForm.props.onSubmit({ preventDefault() {} });
  await Promise.resolve();
  assert.equal(postCalls, 1, 'dois cliques no mesmo frame em Adicionar período do jogo devem disparar apenas 1 POST');
  releasePost();
});

test('Item 2B: botão "Salvar e continuar" na etapa Jogos vinculados usa BusyButton e bloqueia clique duplo', async () => {
  const hooks = makeReact();
  const useActingMod = loadRealUseActing(hooks.api);
  let reviewGets = 0;
  let releaseGet;
  const getPromise = new Promise((resolve) => { releaseGet = resolve; });
  const { default: OwnerRegistration } = load('components/owner/OwnerRegistration.tsx', {
    react: hooks.api,
    '@/components/busy/Busy': { BusyButton: 'BusyButton' },
    '@/components/busy/useActing': useActingMod,
    '@/lib/features': { useFeaturesState: () => ({ data: { ps5_psn_enabled: true }, loading: false }) },
    '@/lib/hooks': { useApi: () => ({ data: { status: 'draft', setup: { connection: true, psn: true, games: true, price: false, availability: false } }, loading: false, reload: async () => {} }) },
    '@/lib/api': { get: async () => { reviewGets += 1; await getPromise; return { status: 'draft', setup: { games: true } }; } },
    './registrationDraft': { DraftFieldsContext: { Provider: 'Provider' }, useDraftValue: (_k, i) => [i, () => {}] },
  });
  hooks.reset();
  const tree = OwnerRegistration({
    initial: { id: 'c1', code: 'PS5-1', name: 'PS5', platform_code: 'PS5', review_status: 'draft' },
    records: [], accounts: [], draftKey: 'c1', startAt: 3, reload: async () => {}, reloadAccounts: async () => {}, onSave: () => true, onClose() {}, onSupport() {},
  });
  const ownerGames = nodes(tree, (n) => n.props?.actions)[0];
  const busyBtn = nodes(ownerGames.props.actions, (n) => n.type === 'BusyButton')[0];
  assert.ok(busyBtn, 'Salvar e continuar em Jogos vinculados deve usar BusyButton');
  busyBtn.props.onClick();
  busyBtn.props.onClick();
  await Promise.resolve();
  assert.equal(reviewGets, 1, 'clique duplo no mesmo frame em Salvar e continuar não deve disparar 2 GET /review');
  releaseGet();
});

test('Itens 3 e 4: Detectar jogo guarda confirmação só em memória (sem localStorage, zera no logout) e reinicia só ao adicionar jogo novo ou alterar jogo detectado', () => {
  const store = new Map();
  const listeners = new Map();
  let setItemCalls = 0;
  const fakeWindow = {
    localStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => { setItemCalls += 1; store.set(k, String(v)); },
      removeItem: (k) => store.delete(k),
    },
    addEventListener: (ev, fn) => {
      if (!listeners.has(ev)) listeners.set(ev, new Set());
      listeners.get(ev).add(fn);
    },
    removeEventListener: (ev, fn) => listeners.get(ev)?.delete(fn),
    dispatchEvent: (ev) => {
      for (const fn of listeners.get(ev.type) ?? []) fn(ev);
    },
  };
  const globals = {
    window: fakeWindow,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
  };
  const loadGuide = (hooks) => load('components/owner/ConsoleStateGuide.tsx', { react: hooks.api }, globals);

  const hooks1 = makeReact();
  const guide1 = loadGuide(hooks1);

  assert.equal(typeof guide1.useDetectGuideAck, 'function', 'useDetectGuideAck deve existir em ConsoleStateGuide');
  assert.equal(typeof guide1.resetDetectGuideAck, 'function', 'resetDetectGuideAck deve existir em ConsoleStateGuide');

  const base = '/owner/consoles/c1';
  const baseOther = '/owner/consoles/c2';
  // Passo 9 ("Teste de conexão com o console") já confirmado no localStorage:
  store.set(`timedefora:console-guide:${base}`, '1');

  const game1 = { game_id: 'g1', title_id: null, title_name: null, detected_at: null, updated_at: '2026-12-01T00:00:00Z' };
  const game2 = { game_id: 'g2', title_id: null, title_name: null, detected_at: null, updated_at: '2026-12-01T00:00:00Z' };

  hooks1.reset();
  let [understood, acknowledge] = guide1.useDetectGuideAck(base, [game1]);
  hooks1.flushEffects();
  hooks1.reset();
  [understood, acknowledge] = guide1.useDetectGuideAck(base, [game1]);
  assert.equal(understood, false, 'confirmar Teste de conexão (passo 9) NÃO pode liberar Detectar jogo (passo 10)');

  // Proprietário clica "Entendi, reconhecer jogos": grava só em memória, NUNCA em localStorage!
  acknowledge(true);
  assert.equal(setItemCalls, 0, 'useDetectGuideAck não deve gravar nada em localStorage');
  hooks1.reset();
  [understood, acknowledge] = guide1.useDetectGuideAck(base, [game1]);
  assert.equal(understood, true, 'após confirmar Entendi no Detectar jogo, deve liberar em memória');

  // Simula recarregamento de página (novo módulo/instância com mesmo localStorage): DEVE voltar bloqueado!
  const hooksReload = makeReact();
  const guideReload = loadGuide(hooksReload);
  hooksReload.reset();
  let [afterReload] = guideReload.useDetectGuideAck(base, [game1]);
  hooksReload.flushEffects();
  hooksReload.reset();
  [afterReload] = guideReload.useDetectGuideAck(base, [game1]);
  assert.equal(afterReload, false, 'recarregar a página (nova carga de módulo) deve voltar a exigir Entendi');

  // Na mesma sessão em memória, trocar de aba (remontar hook no mesmo módulo) mantém a confirmação:
  const hooksRemount = makeReact();
  const sameModuleGuide = guide1;
  // Reconfirma e testa gatilhos de reinício:
  hooks1.reset();
  [understood, acknowledge] = sameModuleGuide.useDetectGuideAck(base, [game1, game2]);
  acknowledge(true);
  hooks1.reset();
  [understood] = sameModuleGuide.useDetectGuideAck(base, [game1, game2]);
  assert.equal(understood, true);

  // Não deve reiniciar: updated_at mudou (edição de roteiro pela equipe), período venceu (game2 saiu) ou troca de console (baseOther)
  hooks1.reset();
  [understood] = sameModuleGuide.useDetectGuideAck(base, [{ ...game1, updated_at: '2026-12-28T01:00:00Z' }]);
  assert.equal(understood, true, 'alteração de updated_at ou vencimento de período não pode reiniciar Entendi');

  hooksRemount.reset();
  const [otherUnderstood] = sameModuleGuide.useDetectGuideAck(baseOther, [game1]);
  assert.equal(otherUnderstood, false, 'outro console começa bloqueado sem apagar o primeiro');
  hooks1.reset();
  [understood] = sameModuleGuide.useDetectGuideAck(base, [game1, game2]);
  assert.equal(understood, true, 'consultar outro console não apaga confirmação do primeiro');

  // DEVE reiniciar (a): adicionou jogo novo (g3)
  const game3 = { game_id: 'g3', title_id: null, title_name: null, detected_at: null, updated_at: null };
  hooks1.reset();
  [understood, acknowledge] = sameModuleGuide.useDetectGuideAck(base, [game1, game2, game3]);
  assert.equal(understood, false, 'adicionar novo jogo deve reiniciar a liberação do Detectar jogo');

  // Reconfirma para [g1, g2, g3]
  acknowledge(true);
  hooks1.reset();
  [understood] = sameModuleGuide.useDetectGuideAck(base, [game1, game2, game3]);
  assert.equal(understood, true);

  // DEVE reiniciar (b): alterou jogo detectado (title_id/detected_at mudou)
  hooks1.reset();
  [understood, acknowledge] = sameModuleGuide.useDetectGuideAck(base, [
    { ...game1, title_id: 'PPSA01547', detected_at: '2026-12-28T00:00:00Z' },
    game2,
    game3,
  ]);
  assert.equal(understood, false, 'alterar jogo detectado deve reiniciar a liberação do Detectar jogo');

  // DEVE reiniciar no logout (evento timedefora:auth-logout)
  acknowledge(true);
  hooks1.reset();
  [understood] = sameModuleGuide.useDetectGuideAck(base, [
    { ...game1, title_id: 'PPSA01547', detected_at: '2026-12-28T00:00:00Z' },
    game2,
    game3,
  ]);
  assert.equal(understood, true);
  fakeWindow.dispatchEvent(new globals.CustomEvent('timedefora:auth-logout'));
  hooks1.reset();
  [understood] = sameModuleGuide.useDetectGuideAck(base, [
    { ...game1, title_id: 'PPSA01547', detected_at: '2026-12-28T00:00:00Z' },
    game2,
    game3,
  ]);
  assert.equal(understood, false, 'logout deve zerar a confirmação em memória');
});

test('Item 3: OwnerGames só chama resetDetectGuideAck ao cadastrar/sugerir jogo novo (não ao editar/excluir/adicionar período)', () => {
  const src = fs.readFileSync(path.join(__dirname, '../src/components/owner/OwnerGames.tsx'), 'utf8');
  const calls = src.match(/resetDetectGuideAck\(/g) ?? [];
  assert.equal(calls.length, 2, 'OwnerGames deve chamar resetDetectGuideAck apenas em Cadastrar jogo e onGameRegistered (sugerir jogo instalado)');
});
