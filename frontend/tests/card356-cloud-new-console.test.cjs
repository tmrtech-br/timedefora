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

test('card 356: console novo (cloudSummary.psapp_ready=false) ainda consulta ps5-cloud-options e confirma junto ao salvar', async () => {
  const harness = createHooksHarness();
  const postCalls = [];
  let resolveCloud;
  const cloudDeferred = new Promise((resolve) => { resolveCloud = resolve; });

  const NativeConnection = loadTs('src/components/NativeConnection.tsx', {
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
  const discoveringHistory = [];

  function render() {
    harness.resetIndex();
    return NativeConnection({
      platform: 'PS5',
      consoleId: 'console-new-1',
      scope: 'admin',
      value: { network_route: 'internet_psn', agent_id: 'agent-1' },
      set: () => {},
      accountId: 'acc-linked-1',
      accounts: [{ id: 'acc-linked-1', label: 'Conta PSN' }],
      optionId: remoteOpt,
      onSelect: (id) => { remoteOpt = id; },
      // Simula console recém-criado: backend retornou psapp_ready=false porque psn_account_id ainda era NULL.
      cloudSummary: { status: 'psapp_required', display_name: null, confirmed_at: null, approved_at: null, revision: null, psapp_ready: false },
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

  // Bug #1 corrigido: ps5-cloud-options FOI chamado mesmo com cloudSummary.psapp_ready === false.
  assert.equal(postCalls.length, 2);
  assert.equal(postCalls[0].url, '/admin/consoles/console-new-1/ps5-cloud-options');
  assert.deepEqual({ ...postCalls[0].body }, { account_id: 'acc-linked-1', agent_id: 'agent-1' });
  assert.equal(postCalls[1].url, '/admin/consoles/console-new-1/ps5-options');

  // Bug #2 corrigido: enquanto ps5-cloud-options não termina, discovering permanece true (Salvar fica travado).
  assert.equal(discoveringHistory[discoveringHistory.length - 1], true);

  // Re-renderiza com Remote Play já carregado e Cloud ainda em andamento: usuário escolhe o PS5 antes do Cloud voltar.
  tree = render();
  assert.match(walkText(tree), /Consultando vínculo Cloud do PS5 no PlayStation App/);
  const remoteSelect = findAll(tree, (n) => n.type === 'select' && findAll(n, (o) => o.type === 'option' && o.props?.value === 'rp-opt-1').length > 0)[0];
  assert.ok(remoteSelect, 'select de console PS5 deve estar visível');
  remoteSelect.props.onChange({ target: { value: 'rp-opt-1' } });
  assert.equal(remoteOpt, 'rp-opt-1');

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

  assert.equal(discoveringHistory[discoveringHistory.length - 1], false);
  assert.equal(cloudOpt, 'cloud-opt-1');
  assert.equal(cloudConf, true);
  assert.deepEqual(
    { ...cloud.unifiedCloudFields({ optionId: cloudOpt, confirmed: cloudConf }) },
    { ps5_cloud_option_id: 'cloud-opt-1', ps5_cloud_confirmed: true },
  );
});

test('card 356: normalização de nome tolera espaços/caracteres invisíveis sem auto-confirmar nomes diferentes', () => {
  const opt = (name, id) => ({
    name, platform: 'PS5', cloud_ready: true, duplicate_name: false, previously_linked_on_hardware: false, option_id: id,
  });
  const same = cloud.resolveCloudAutoSelection({
    remoteName: '  PS5-TDF-0001\u200B ',
    explicitRemoteChoice: true,
    options: [opt('PS5-TDF-0001', 'c1')],
  });
  assert.deepEqual({ ...same }, { optionId: 'c1', confirmed: true, auto: true });

  const diff = cloud.resolveCloudAutoSelection({
    remoteName: 'PS5 Sala',
    explicitRemoteChoice: true,
    options: [opt('PS5 Quarto', 'c2')],
  });
  assert.deepEqual({ ...diff }, { optionId: 'c2', confirmed: false, auto: false });
});

test('card 356: Ps5CloudBinding abre automaticamente quando conexão já está salva sem vínculo Cloud e não trava por psapp_ready velho', () => {
  const reactMock = {
    useEffect: () => {},
    useRef: (v) => ({ current: v }),
    useState: (init) => [typeof init === 'function' ? init() : init, () => {}],
  };
  const Ps5CloudBinding = loadTs('src/components/Ps5CloudBinding.tsx', {
    react: reactMock,
    '@/components/ui': {
      Alert: ({ children }) => React.createElement('div', { 'data-alert': true }, children),
      Field: ({ label, children }) => React.createElement('label', null, label, children),
      Modal: ({ children }) => React.createElement('div', null, children),
      StatusPill: ({ status }) => React.createElement('span', null, status),
    },
    '@/lib/api': { ApiError: class ApiError extends Error {}, del: async () => {}, post: async () => {}, put: async () => {}, safeErrorMessage: (e) => String(e) },
    '@/lib/features': { useFeatures: () => ({ psapp_link_enabled: true }) },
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
