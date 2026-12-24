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

/** Mini harness de hooks React para exercitar interações reais em NativeConnection. */
function createHooksHarness() {
  const states = [];
  const refs = [];
  const effects = [];
  let si = 0;
  let ri = 0;
  let ei = 0;
  const reactMock = {
    useState: (init) => {
      const idx = si++;
      if (!(idx in states)) states[idx] = typeof init === 'function' ? init() : init;
      return [states[idx], (next) => { states[idx] = typeof next === 'function' ? next(states[idx]) : next; }];
    },
    useRef: (init) => {
      const idx = ri++;
      if (!(idx in refs)) refs[idx] = { current: init };
      return refs[idx];
    },
    useEffect: (fn, deps) => {
      const idx = ei++;
      const prev = effects[idx];
      const changed = !prev || !deps || deps.some((d, i) => !Object.is(d, prev.deps[i]));
      if (changed) {
        prev?.cleanup?.();
        const cleanup = fn();
        effects[idx] = { deps, cleanup: typeof cleanup === 'function' ? cleanup : undefined };
      }
    },
  };
  return {
    reactMock,
    resetIndex: () => { si = 0; ri = 0; ei = 0; },
  };
}

const cloud = loadTs('src/lib/ps5Cloud.ts');

for (const change of ['selection', 'console', 'account', 'route', 'agent']) {
  test(`card 361 revisão: troca externa de ${change} invalida confirmação no pai sem salvar`, () => {
    const harness = createHooksHarness();
    const Native = loadTs('src/components/NativeConnection.tsx', {
    '@/components/owner/OwnerActionRecovery': { OwnerActionRecovery: () => null },
    '@/components/busy/Busy': { BusyButton: 'button', BusyOverlay: () => null },
      react: harness.reactMock,
      '@/app/configuracoes/settings.module.css': { default: {} },
      '@/components/ui': { Alert: () => null, Field: () => null },
      '@/components/VideoQualityPanel': { default: () => null },
      '@/lib/api': {}, '@/lib/ps5Cloud': cloud,
    }).default;
    let cloudId = '', confirmed = false;
    const props = { platform: 'PS5', scope: 'admin', consoleId: 'c1', accountId: 'a1',
      value: { network_route: 'internet_psn', agent_id: 'ag1', ps5_selection_id: 's1' },
      set: () => {}, optionId: '', onSelect: () => {},
      onSelectCloud: (id) => { cloudId = id; }, onConfirmCloud: (value) => { confirmed = value; } };
    const render = () => {
      harness.resetIndex();
      return Native({ ...props, cloudOptionId: cloudId, cloudConfirmed: confirmed });
    };
    render();
    cloudId = 'old-cloud-option'; confirmed = true;
    render();
    if (change === 'selection') props.value.ps5_selection_id = 's2';
    if (change === 'console') props.consoleId = 'c2';
    if (change === 'account') props.accountId = 'a2';
    if (change === 'route') props.value.network_route = 'lan';
    if (change === 'agent') props.value.agent_id = 'ag2';
    render();
    assert.equal(cloudId, '', 'opção do contexto anterior deve ser removida do pai');
    assert.equal(confirmed, false, 'confirmação antiga não pode ser reutilizada');
    assert.deepEqual({ ...cloud.unifiedCloudFields({ optionId: cloudId, confirmed }) }, {});
  });
}

test('card 356: console novo (antes do primeiro salvamento) consulta ps5-cloud-options e confirma junto ao salvar', async () => {
  const harness = createHooksHarness();
  const postCalls = [];
  let resolveCloud;
  const cloudDeferred = new Promise((resolve) => { resolveCloud = resolve; });

  const NativeConnection = loadTs('src/components/NativeConnection.tsx', {
    '@/components/owner/OwnerActionRecovery': { OwnerActionRecovery: () => null },
    '@/components/busy/Busy': { BusyButton: 'button', BusyOverlay: () => null },
    react: harness.reactMock,
    '@/app/configuracoes/settings.module.css': { default: { switchRow: 'sw', toggle: 'tg' } },
    '@/components/ui': {
      Alert: ({ children }) => React.createElement('div', { 'data-alert': true }, children),
      Field: ({ label, children }) => React.createElement('label', null, label, children),
    },
    '@/components/VideoQualityPanel': { default: () => null },
    '@/lib/api': {
      ApiError: class ApiError extends Error {},
      safeErrorMessage: (e) => String(e),
      post: (url, body) => {
        postCalls.push({ url, body });
        if (url.endsWith('/ps5-options')) {
          return Promise.resolve({
            options: [{ name: 'PS5-TDF-0001', platform: 'PS5', remoteplay_enabled: true, option_id: 'rp-opt-1' }],
          });
        }
        if (url.endsWith('/ps5-cloud-options')) {
          return cloudDeferred;
        }
        throw new Error(`unexpected POST ${url}`);
      },
    },
    '@/lib/ps5Cloud': cloud,
  }).default;

  let remoteOpt = '';
  let cloudOpt = '';
  let cloudConf = false;
  let savedId = '';
  const discoveringHistory = [];

  function render() {
    harness.resetIndex();
    return NativeConnection({
      platform: 'PS5',
      consoleId: 'console-new-1',
      scope: 'admin',
      value: { network_route: 'internet_psn', agent_id: 'agent-1', ps5_selection_id: savedId },
      set: () => {},
      accountId: 'acc-linked-1',
      accounts: [{ id: 'acc-linked-1', label: 'Conta PSN' }],
      optionId: remoteOpt,
      onSelect: (id) => { remoteOpt = id; },
      cloudOptionId: cloudOpt,
      onSelectCloud: (id) => { cloudOpt = id; },
      cloudConfirmed: cloudConf,
      onConfirmCloud: (c) => { cloudConf = c; },
      onDiscoveringChange: (d) => { discoveringHistory.push(d); },
    });
  }

  let tree = render();
  const discoverBtn = findAll(tree, (n) => n.type === 'button' && walkText(n).includes('Consultar consoles PS5'))[0];
  assert.ok(discoverBtn, 'botão Consultar consoles PS5 deve existir');

  // Dispara consulta: ps5-options resolve imediatamente, ps5-cloud-options continua pendente.
  discoverBtn.props.onClick();
  await new Promise((r) => setImmediate(r));

  // Bug #1 corrigido: ps5-cloud-options FOI chamado sem curto-circuito por estado salvo velho.
  assert.equal(postCalls.length, 2);
  assert.equal(postCalls[0].url, '/admin/consoles/console-new-1/ps5-cloud-options');
  assert.deepEqual({ ...postCalls[0].body }, { account_id: 'acc-linked-1', agent_id: 'agent-1' });
  assert.equal(postCalls[1].url, '/admin/consoles/console-new-1/ps5-options');

  // Re-renderiza com Remote Play já carregado e Cloud ainda em andamento: discovering permanece true (Salvar fica travado).
  tree = render();
  assert.equal(discoveringHistory[discoveringHistory.length - 1], true);
  assert.doesNotMatch(walkText(tree), /Consultando vínculo Cloud do PS5 no PlayStation App/, 'card 362: antes de escolher o console não há card Cloud');
  const remoteSelect = findAll(tree, (n) => n.type === 'select' && findAll(n, (o) => o.type === 'option' && o.props?.value === 'rp-opt-1').length > 0)[0];
  assert.ok(remoteSelect, 'select de console PS5 deve estar visível');
  const confirmation = findAll(tree, (n) => n.props?.label === 'Console PS5 da conta')[0];
  assert.match(confirmation.props.hint, /confirmo.*pertence a este cadastro.*autorizo o vínculo Cloud/);
  remoteSelect.props.onChange({ target: { value: 'rp-opt-1' } });
  assert.equal(remoteOpt, 'rp-opt-1');
  tree = render();
  assert.match(walkText(tree), /Consultando vínculo Cloud do PS5 no PlayStation App/);

  // Agora ps5-cloud-options conclui com o mesmo nome: deve auto-confirmar sem exigir 2º pedido!
  resolveCloud({
    online_id: 'ContaPSApp',
    options: [{
      name: 'PS5-TDF-0001',
      platform: 'PS5',
      cloud_ready: true,
      duplicate_name: false,
      previously_linked_on_hardware: false,
      option_id: 'cloud-opt-1',
    }],
  });
  await new Promise((r) => setImmediate(r));
  tree = render();

  const cloudCard = findAll(tree, (n) => n.type === 'div' && n.props.className === 'stack'
    && walkText(n).startsWith('Vínculo Cloud do PS5'))[0];
  assert.ok(cloudCard);
  assert.equal(findAll(cloudCard, (n) => ['button', 'select', 'input'].includes(n.type)).length, 0,
    'card 361: correspondência automática deve mostrar somente estado');

  assert.equal(discoveringHistory[discoveringHistory.length - 1], false);
  assert.equal(cloudOpt, 'cloud-opt-1');
  assert.equal(cloudConf, true);
  assert.deepEqual(
    { ...cloud.unifiedCloudFields({ optionId: cloudOpt, confirmed: cloudConf }) },
    { ps5_cloud_option_id: 'cloud-opt-1', ps5_cloud_confirmed: true },
  );
  // Após salvar, o pai fornece a seleção persistida e limpa as opções temporárias.
  // A consulta antiga não pode reaparecer como formulário manual contraditório.
  savedId = 'saved-selection-1'; remoteOpt = ''; cloudOpt = ''; cloudConf = false;
  tree = render();
  assert.equal(findAll(tree, (n) => n.props?.label === 'Console PS5 no PlayStation App (Cloud)').length, 0);
  assert.doesNotMatch(walkText(tree), /Não foi possível identificar sozinho/);
});

for (const scope of ['admin', 'owner']) {
  for (const match of ['same', 'different', 'duplicate']) {
    test(`card 361: Cloud ${match}, ${scope}, consulta Cloud concluída antes da escolha Remote Play`, async () => {
      const harness = createHooksHarness();
      const options = match === 'duplicate'
        ? [{ name: 'PS5 Sala', option_id: null, duplicate_name: true }, { name: 'ps5 sala', option_id: null, duplicate_name: true }]
        : [{ name: match === 'same' ? 'PS5 Sala' : 'PS5 Quarto', option_id: 'cloud-1', cloud_ready: true }];
      const Native = loadTs('src/components/NativeConnection.tsx', {
    '@/components/owner/OwnerActionRecovery': { OwnerActionRecovery: () => null },
    '@/components/busy/Busy': { BusyButton: 'button', BusyOverlay: () => null },
        react: harness.reactMock,
        '@/app/configuracoes/settings.module.css': { default: {} },
        '@/components/ui': { Alert: () => null, Field: () => null, Modal: () => null },
        '@/components/VideoQualityPanel': { default: () => null },
        '@/lib/api': { ApiError: Error, safeErrorMessage: String, post: async (url) => url.endsWith('/ps5-cloud-options')
          ? { options } : { options: [{ name: 'PS5 Sala', option_id: 'rp-1', remoteplay_enabled: true }] } },
        '@/lib/ps5Cloud': cloud,
      }).default;
      let remoteId = '', cloudId = '', confirmed = false;
      const render = () => {
        harness.resetIndex();
        return Native({ platform: 'PS5', consoleId: 'c1', scope,
          value: { network_route: 'internet_psn', agent_id: 'ag1' }, accountId: 'a1', set: () => {},
          optionId: remoteId, onSelect: (id) => { remoteId = id; },
          cloudOptionId: cloudId, onSelectCloud: (id) => { cloudId = id; },
          cloudConfirmed: confirmed, onConfirmCloud: (value) => { confirmed = value; } });
      };
      let tree = render();
      findAll(tree, (n) => n.type === 'button' && walkText(n).includes('Consultar consoles PS5'))[0].props.onClick();
      await new Promise((resolve) => setImmediate(resolve));
      tree = render();
      assert.equal(confirmed, false, 'consultar não confirma sem escolha explícita');
      findAll(tree, (n) => n.type === 'select' && findAll(n, (o) => o.props?.value === 'rp-1').length)[0]
        .props.onChange({ target: { value: 'rp-1' } });
      tree = render();
      const card = findAll(tree, (n) => n.type === 'div' && n.props.className === 'stack'
        && walkText(n).startsWith('Vínculo Cloud do PS5'))[0];
      if (match === 'same') {
        assert.equal(cloudId, 'cloud-1');
        assert.equal(confirmed, true);
        assert.match(walkText(card), /automaticamente ao salvar/);
        assert.equal(findAll(card, (n) => ['button', 'select', 'input'].includes(n.type)).length, 0);
      } else {
        assert.equal(confirmed, false);
        assert.equal(cloudId, '');
        assert.doesNotMatch(walkText(card), /automaticamente ao salvar/);
        assert.equal(findAll(card, (n) => n.type === 'select' || (n.type === 'input')).length, 0, 'sem seletor nem checkbox no card');
        if (match === 'duplicate') {
          // sem correspondência utilizável: botão abre a tela; opções duplicadas ficam desabilitadas
          const other = findAll(card, (n) => n.type === 'button' && walkText(n).includes('Usar outro console Cloud'))[0];
          other.props.onClick();
          tree = render();
          assert.equal(findAll(tree, (n) => n.type === 'option' && n.props.disabled).length, 2);
        } else {
          const other = findAll(card, (n) => n.type === 'button' && walkText(n).includes('Usar outro console Cloud'))[0];
          assert.ok(other);
          other.props.onClick();
          tree = render();
          const dialog = findAll(tree, (n) => n.props?.title === 'Usar outro console Cloud')[0];
          assert.ok(dialog, 'tela própria aberta');
          assert.equal(findAll(dialog, (n) => n.type === 'input').length, 0, 'sem checkbox na tela');
          const useBtn = () => findAll(findAll(render(), (n) => n.props?.title === 'Usar outro console Cloud')[0], (n) => n.type === 'button' && walkText(n) === 'Usar este')[0];
          assert.equal(useBtn().props.disabled, true, 'Usar este exige escolher');
          findAll(dialog, (n) => n.type === 'select')[0].props.onChange({ target: { value: 'cloud-1' } });
          assert.equal(cloudId, '', 'escolher no seletor não confirma; só "Usar este"');
          useBtn().props.onClick();
          assert.equal(cloudId, 'cloud-1');
          assert.equal(confirmed, true, 'escolha explícita é a confirmação');
          tree = render();
          assert.equal(findAll(tree, (n) => n.props?.title === 'Usar outro console Cloud').length, 0, 'volta mostrando só o estado');
          assert.match(walkText(tree), /Vínculo Cloud:\s+PS5 Quarto/);
          // limpar/trocar o console Remote Play revoga a escolha manual
          findAll(tree, (n) => n.type === 'select' && findAll(n, (o) => o.props?.value === 'rp-1').length)[0]
            .props.onChange({ target: { value: '' } });
          assert.equal(cloudId, '');
          assert.equal(confirmed, false, 'limpar seleção Remote Play revoga a escolha Cloud');
        }
      }
    });
  }
}

test('card 356: falha psapp_link_required (409) exibe erro seguro, não confirma Cloud e libera estado de consulta', async () => {
  const harness = createHooksHarness();
  class FakeApiError extends Error {
    constructor(message, code = 'psapp_link_required', status = 409) {
      super(message);
      this.code = code;
      this.status = status;
    }
  }
  const NativeConnection = loadTs('src/components/NativeConnection.tsx', {
    '@/components/owner/OwnerActionRecovery': { OwnerActionRecovery: () => null },
    '@/components/busy/Busy': { BusyButton: 'button', BusyOverlay: () => null },
    react: harness.reactMock,
    '@/app/configuracoes/settings.module.css': { default: { switchRow: 'sw', toggle: 'tg' } },
    '@/components/ui': {
      Alert: ({ children }) => React.createElement('div', { 'data-alert': true }, children),
      Field: ({ label, children }) => React.createElement('label', null, label, children),
    },
    '@/components/VideoQualityPanel': { default: () => null },
    '@/lib/api': {
      ApiError: FakeApiError,
      safeErrorMessage: (e) => e.message,
      post: (url) => {
        if (url.endsWith('/ps5-options')) {
          return Promise.resolve({
            options: [{ name: 'PS5-TDF-0001', platform: 'PS5', remoteplay_enabled: true, option_id: 'rp-opt-1' }],
          });
        }
        if (url.endsWith('/ps5-cloud-options')) {
          return Promise.reject(new FakeApiError('Conclua o vínculo do PlayStation App nesta conta antes de consultar o PS5 Cloud.'));
        }
        throw new Error(`unexpected POST ${url}`);
      },
    },
    '@/lib/ps5Cloud': cloud,
  }).default;

  let remoteOpt = '';
  let cloudOpt = '';
  let cloudConf = false;
  const discoveringHistory = [];

  function render() {
    harness.resetIndex();
    return NativeConnection({
      platform: 'PS5',
      consoleId: 'console-nopsapp-1',
      scope: 'admin',
      value: { network_route: 'internet_psn', agent_id: 'agent-1' },
      set: () => {},
      accountId: 'acc-no-psapp',
      accounts: [{ id: 'acc-no-psapp', label: 'Conta sem PS App' }],
      optionId: remoteOpt,
      onSelect: (id) => { remoteOpt = id; },
      cloudOptionId: cloudOpt,
      onSelectCloud: (id) => { cloudOpt = id; },
      cloudConfirmed: cloudConf,
      onConfirmCloud: (c) => { cloudConf = c; },
      onDiscoveringChange: (d) => { discoveringHistory.push(d); },
    });
  }

  let tree = render();
  const discoverBtn = findAll(tree, (n) => n.type === 'button' && walkText(n).includes('Consultar consoles PS5'))[0];
  discoverBtn.props.onClick();
  await new Promise((r) => setImmediate(r));
  tree = render();
  findAll(tree, (n) => n.type === 'select' && findAll(n, (o) => o.props?.value === 'rp-opt-1').length)[0]
    .props.onChange({ target: { value: 'rp-opt-1' } });
  tree = render();

  assert.match(walkText(tree), /Conclua o vínculo do PlayStation App nesta conta antes de consultar o PS5 Cloud/);
  assert.equal(cloudOpt, '');
  assert.equal(cloudConf, false);
  assert.deepEqual({ ...cloud.unifiedCloudFields({ optionId: cloudOpt, confirmed: cloudConf }) }, {});
  assert.equal(discoveringHistory[discoveringHistory.length - 1], false);
});

test('card 356: normalização alinhada ao backend (strip+casefold estrito; espaços internos, invisíveis e nomes parecidos não auto-confirmam)', () => {
  const opt = (name, id, extra = {}) => ({
    name, platform: 'PS5', cloud_ready: true, duplicate_name: false, previously_linked_on_hardware: false, option_id: id, ...extra,
  });
  // Espaços nas pontas + maiúsculas/minúsculas (mesma regra strip+casefold do backend) -> confirma.
  const same = cloud.resolveCloudAutoSelection({
    remoteName: '  PS5-TDF-0001  ',
    explicitRemoteChoice: true,
    options: [opt('ps5-tdf-0001', 'c1')],
  });
  assert.deepEqual({ ...same }, { optionId: 'c1', confirmed: true, auto: true });

  // Espaço interno diferente NÃO colapsa e NÃO auto-confirma (alinhado ao backend).
  const innerSpace = cloud.resolveCloudAutoSelection({
    remoteName: 'PS5  Sala',
    explicitRemoteChoice: true,
    options: [opt('PS5 Sala', 'c1')],
  });
  assert.equal(innerSpace, null);

  // Caractere invisível diferente NÃO auto-confirma.
  const invisible = cloud.resolveCloudAutoSelection({
    remoteName: 'PS5-TDF-0001\u200B',
    explicitRemoteChoice: true,
    options: [opt('PS5-TDF-0001', 'c1')],
  });
  assert.equal(invisible, null);

  // Nomes parecidos NÃO auto-confirmam.
  const similar = cloud.resolveCloudAutoSelection({
    remoteName: 'PS5 Sala',
    explicitRemoteChoice: true,
    options: [opt('PS5 Sala 2', 'c2')],
  });
  assert.equal(similar, null);

  // Dois consoles duplicados apenas por caixa/espaços nas pontas (backend marca duplicate_name e option_id=null) -> null.
  const dup = cloud.resolveCloudAutoSelection({
    remoteName: 'PS5 Sala',
    explicitRemoteChoice: true,
    options: [
      opt('  PS5 Sala ', null, { duplicate_name: true }),
      opt('ps5 sala', null, { duplicate_name: true }),
    ],
  });
  assert.equal(dup, null);
});

test('card 356: Ps5CloudBinding abre automaticamente quando conexão já está salva sem vínculo Cloud e não trava por psapp_ready velho', () => {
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
    '@/lib/features': { useFeatures: () => ({ psapp_link_enabled: true }) },
    '@/lib/format': { dateTime: String },
    '@/lib/ps5Cloud': cloud,
  }).default;

  // Conexão já salva, mas vínculo Cloud faltando -> expande direto com o botão de consulta e aviso de que preserva os testes.
  const savedMissing = Ps5CloudBinding({
    id: 'ps5-cloud-binding',
    consoleId: 'c1',
    scope: 'admin',
    accountId: 'a1',
    agentId: 'ag1',
    unifiedInForm: true,
    connectionSaved: true,
    summary: { status: 'missing', display_name: null, confirmed_at: null, approved_at: null, revision: null, psapp_ready: true },
    onChanged: () => {},
  });
  const savedText = walkText(savedMissing);
  assert.match(savedText, /Consultar PS5 no PlayStation App/);
  assert.match(savedText, /sem precisar refazer os testes/);

  // Console ainda não salvo (fluxo unificado novo) -> continua recolhido (sem 2º pedido).
  const brandNew = Ps5CloudBinding({
    consoleId: 'c1',
    scope: 'admin',
    accountId: 'a1',
    agentId: 'ag1',
    unifiedInForm: true,
    connectionSaved: false,
    summary: { status: 'psapp_required', display_name: null, confirmed_at: null, approved_at: null, revision: null, psapp_ready: false },
    onChanged: () => {},
  });
  assert.match(walkText(brandNew), /não precisa vincular de novo aqui/);
  assert.doesNotMatch(walkText(brandNew), /Consultar PS5 no PlayStation App/);

  // Mesmo com summary.psapp_ready=false, o botão Consultar não fica desabilitado se conta e agente existem.
  const stalePsapp = Ps5CloudBinding({
    consoleId: 'c1',
    scope: 'admin',
    accountId: 'a1',
    agentId: 'ag1',
    unifiedInForm: false,
    connectionSaved: true,
    summary: { status: 'psapp_required', display_name: null, confirmed_at: null, approved_at: null, revision: null, psapp_ready: false },
    onChanged: () => {},
  });
  const queryBtn = findAll(stalePsapp, (n) => n.type === 'button' && walkText(n).includes('Consultar PS5 no PlayStation App'))[0];
  assert.ok(queryBtn);
  assert.equal(queryBtn.props.disabled, false);
});

test('card 359: telas reais exibem somente estado Cloud, inclusive ao reabrir conexão salva', () => {
  const Component = loadTs('src/components/Ps5CloudBinding.tsx', {
    '@/components/owner/OwnerActionRecovery': { OwnerActionRecovery: () => null },
    '@/components/busy/Busy': { BusyButton: 'button', BusyOverlay: () => null },
    react: { useEffect: () => {}, useRef: (v) => ({ current: v }), useState: (v) => [v, () => {}] },
    '@/components/ui': { StatusPill: () => null },
    '@/lib/api': {},
    '@/lib/features': { useFeatures: () => ({ psapp_link_enabled: true }) },
    '@/lib/format': { dateTime: String },
    '@/lib/ps5Cloud': cloud,
  }).default;
  for (const scope of ['admin', 'owner']) {
    for (const status of ['missing', 'psapp_required', 'active', 'proposed']) {
      const rendered = Component({ consoleId: 'c1', scope, accountId: 'a1', agentId: 'ag1',
        statusOnly: true, connectionSaved: true, forceExpandKey: 1,
        summary: { status, display_name: 'PS5 Sala' }, onChanged: () => {} });
      assert.equal(findAll(rendered, (n) => ['button', 'select', 'input'].includes(n.type)).length, 0);
      assert.doesNotMatch(walkText(rendered), /Confirmar vínculo Cloud|Consultar PS5 no PlayStation App/);
    }
  }
  for (const file of ['admin/Consoles.tsx', 'owner/OwnerConnection.tsx']) {
    const source = fs.readFileSync(path.join(__dirname, '../src/components', file), 'utf8');
    assert.match(source, /<Ps5CloudBinding\s+statusOnly/);
  }
});

test('card 356: banner e tela de Publicação levam direto ao vínculo Cloud com botão de ação e bloqueiam salvar durante consulta', () => {
  const missing = { status: 'missing', display_name: null, confirmed_at: null, approved_at: null, revision: null, psapp_ready: true };
  const psappMissing = { status: 'psapp_required', display_name: null, confirmed_at: null, approved_at: null, revision: null, psapp_ready: false };

  const bAdmin = cloud.cloudMissingBanner(missing, { scope: 'admin', psappLinkEnabled: true, method: 'remote_play_native' });
  assert.equal(bAdmin.actionLabel, 'Confirmar vínculo Cloud agora');

  const bPsapp = cloud.cloudMissingBanner(psappMissing, { scope: 'admin', psappLinkEnabled: true, method: 'remote_play_native' });
  assert.match(bPsapp.title, /Publicação bloqueada/);
  assert.equal(bPsapp.actionLabel, 'Ir para Conexão e transmissão');

  const consolesSrc = fs.readFileSync(path.join(__dirname, '../src/components/admin/Consoles.tsx'), 'utf8');
  assert.match(consolesSrc, /onDiscoveringChange=\{setDiscovering\}/);
  assert.match(consolesSrc, /disabled=\{busy \|\| discovering \|\|/);
  assert.match(consolesSrc, /goToCloudBinding/);
  assert.match(consolesSrc, /connectionSaved=\{savedMethod !== 'unconfigured'\}/);
  assert.match(consolesSrc, /forceExpandKey=\{cloudFocusSeq\}/);

  const ownerConnSrc = fs.readFileSync(path.join(__dirname, '../src/components/owner/OwnerConnection.tsx'), 'utf8');
  assert.match(ownerConnSrc, /onDiscoveringChange=\{setDiscovering\}/);
  assert.match(ownerConnSrc, /disabled=\{busy \|\| discovering \|\| locked/);

  const ownerReviewSrc = fs.readFileSync(path.join(__dirname, '../src/components/OwnerReviewPanel.tsx'), 'utf8');
  assert.match(ownerReviewSrc, /Vínculo Cloud do PS5 ativo/);
  assert.match(ownerReviewSrc, /onGoToConnection/);
});
