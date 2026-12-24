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
const tick = () => new Promise((r) => setImmediate(r));
const copt = (name, id, extra = {}) => ({ name, platform: 'PS5', cloud_ready: true, duplicate_name: false, previously_linked_on_hardware: false, option_id: id, ...extra });

/** Monta NativeConnection com pai simulado (estado de remote/cloud/confirmação), como Consoles.tsx/OwnerConnection.tsx. */
function setup({ cloudOptions, scope = 'admin', remoteName = 'PS5 Sala' }) {
  const harness = createHooksHarness();
  const Native = loadTs('src/components/NativeConnection.tsx', {
    '@/components/owner/OwnerActionRecovery': { OwnerActionRecovery: () => null },
    '@/components/busy/Busy': { BusyButton: 'button', BusyOverlay: () => null },
    react: harness.reactMock,
    '@/app/configuracoes/settings.module.css': { default: {} },
    '@/components/ui': { Alert: () => null, Field: () => null, Modal: () => null },
    '@/components/VideoQualityPanel': { default: () => null },
    '@/lib/api': { ApiError: Error, safeErrorMessage: String, post: async (url) => url.endsWith('/ps5-cloud-options')
      ? { online_id: 'ContaPS', options: cloudOptions }
      : { options: [{ name: remoteName, option_id: 'rp-1', remoteplay_enabled: true }, { name: 'PS5 Outro RP', option_id: 'rp-2', remoteplay_enabled: true }] } },
    '@/lib/ps5Cloud': cloud,
  }).default;
  const parent = { remote: '', cloud: '', confirmed: false };
  const render = () => {
    harness.resetIndex();
    return Native({ platform: 'PS5', consoleId: 'c1', scope, value: { network_route: 'internet_psn', agent_id: 'ag1' },
      accountId: 'a1', set: () => {}, optionId: parent.remote, onSelect: (id) => { parent.remote = id; },
      cloudOptionId: parent.cloud, onSelectCloud: (id) => { parent.cloud = id; },
      cloudConfirmed: parent.confirmed, onConfirmCloud: (v) => { parent.confirmed = v; } });
  };
  const cardOf = (tree) => findAll(tree, (n) => n.type === 'div' && n.props.className === 'stack' && walkText(n).startsWith('Vínculo Cloud do PS5'))[0];
  const interactive = (node) => findAll(node, (n) => ['button', 'select', 'input', 'textarea'].includes(n.type));
  const dialogOf = (tree) => findAll(tree, (n) => n.props?.title === 'Usar outro console Cloud')[0];
  const query = async () => {
    findAll(render(), (n) => n.type === 'button' && walkText(n).includes('Consultar consoles PS5'))[0].props.onClick();
    await tick();
    return render();
  };
  const chooseRemote = (id) => {
    findAll(render(), (n) => n.type === 'select' && findAll(n, (o) => o.props?.value === 'rp-1').length)[0]
      .props.onChange({ target: { value: id } });
    return render();
  };
  return { parent, render, cardOf, interactive, dialogOf, query, chooseRemote };
}

for (const scope of ['admin', 'owner']) {
  test(`card 362 (${scope}): sem console escolhido o card Cloud não existe (só dica de uma linha, sem seletor/checkbox)`, async () => {
    const t = setup({ scope, cloudOptions: [copt('PS5 Sala', 'cloud-1', { previously_linked_on_hardware: true })] });
    const tree = await t.query();
    assert.equal(t.cardOf(tree), undefined);
    assert.equal(findAll(tree, (n) => n.type === 'input' && n.props.type === 'checkbox' && n.props.role !== 'switch').length, 0);
    assert.equal(findAll(tree, (n) => n.type === 'select' && findAll(n, (o) => o.props?.value === 'cloud-1').length).length, 0, 'sem seletor Cloud pré-preenchido');
    assert.doesNotMatch(walkText(tree), /Confirmo que|Marque abaixo|Usar outro console Cloud|PS5 Sala\s+é o mesmo/);
    assert.match(walkText(tree), /O vínculo Cloud é feito junto ao salvar, depois de escolher o console/);
    assert.equal(t.parent.cloud, '', 'nada pré-selecionado no pai');
    assert.equal(t.parent.confirmed, false);
  });

  test(`card 362 (${scope}): mesmo console -> só o estado; vínculo anterior do aparelho restaurado automaticamente; sem checkbox`, async () => {
    const t = setup({ scope, cloudOptions: [copt('ps5 sala', 'cloud-1', { previously_linked_on_hardware: true })] });
    await t.query();
    const tree = t.chooseRemote('rp-1');
    const card = t.cardOf(tree);
    assert.ok(card);
    assert.equal(t.interactive(card).length, 0, 'sem seletor, sem checkbox, sem botão');
    assert.match(walkText(card), /automaticamente ao salvar/);
    assert.match(walkText(card), /vínculo anterior deste aparelho será restaurado automaticamente/);
    assert.doesNotMatch(walkText(tree), /Marque abaixo|Confirmo que/);
    assert.equal(t.parent.cloud, 'cloud-1');
    assert.equal(t.parent.confirmed, true, 'escolha do console é a confirmação (derivada para o servidor)');
    assert.deepEqual({ ...cloud.unifiedCloudFields({ optionId: t.parent.cloud, confirmed: t.parent.confirmed }) },
      { ps5_cloud_option_id: 'cloud-1', ps5_cloud_confirmed: true });
  });

  test(`card 362 (${scope}): sem correspondência -> botão abre tela própria (Cancelar/Usar este); nunca confirma console diferente sozinho`, async () => {
    const t = setup({ scope, cloudOptions: [copt('PS5-481', 'cloud-481')] });
    await t.query();
    let tree = t.chooseRemote('rp-1');
    assert.equal(t.parent.cloud, '', 'console de outro aparelho com nome diferente NÃO é pré-preenchido');
    assert.equal(t.parent.confirmed, false);
    const card = t.cardOf(tree);
    assert.equal(findAll(card, (n) => n.type === 'select' || n.type === 'input').length, 0);
    const buttons = findAll(card, (n) => n.type === 'button');
    assert.deepEqual(buttons.map(walkText), ['Usar outro console Cloud']);
    assert.equal(t.dialogOf(tree), undefined);
    buttons[0].props.onClick();
    tree = t.render();
    const dialog = t.dialogOf(tree);
    assert.ok(dialog, 'tela própria');
    assert.equal(findAll(dialog, (n) => n.type === 'input').length, 0, 'sem checkbox');
    assert.equal(findAll(dialog, (n) => n.type === 'select').length, 1, 'UMA escolha');
    assert.deepEqual(findAll(dialog, (n) => n.type === 'button').map(walkText), ['Cancelar', 'Usar este']);
    // Cancelar não altera nada
    findAll(dialog, (n) => n.type === 'button' && walkText(n) === 'Cancelar')[0].props.onClick();
    tree = t.render();
    assert.equal(t.dialogOf(tree), undefined);
    assert.equal(t.parent.cloud, '');
    // Escolher no seletor ainda não confirma; "Usar este" confirma e volta só com o estado.
    findAll(t.cardOf(tree), (n) => n.type === 'button')[0].props.onClick();
    tree = t.render();
    findAll(t.dialogOf(tree), (n) => n.type === 'select')[0].props.onChange({ target: { value: 'cloud-481' } });
    assert.equal(t.parent.cloud, '');
    findAll(t.dialogOf(t.render()), (n) => n.type === 'button' && walkText(n) === 'Usar este')[0].props.onClick();
    tree = t.render();
    assert.equal(t.parent.cloud, 'cloud-481');
    assert.equal(t.parent.confirmed, true);
    assert.equal(t.dialogOf(tree), undefined);
    assert.match(walkText(t.cardOf(tree)), /Vínculo Cloud:\s+PS5-481/);
    assert.equal(findAll(t.cardOf(tree), (n) => n.type === 'select' || n.type === 'input').length, 0);
  });

  test(`card 362 (${scope}): trocar o console limpa a escolha/estado Cloud`, async () => {
    const t = setup({ scope, cloudOptions: [copt('PS5 Sala', 'cloud-1'), copt('PS5 Quarto', 'cloud-2')] });
    await t.query();
    t.chooseRemote('rp-1');
    assert.equal(t.parent.cloud, 'cloud-1');
    // outro console Remote Play sem correspondência: limpa o automático
    let tree = t.chooseRemote('rp-2');
    assert.equal(t.parent.cloud, '');
    assert.equal(t.parent.confirmed, false);
    // escolha manual, depois troca de console: limpa
    findAll(t.cardOf(tree), (n) => n.type === 'button')[0].props.onClick();
    findAll(t.dialogOf(t.render()), (n) => n.type === 'select')[0].props.onChange({ target: { value: 'cloud-2' } });
    findAll(t.dialogOf(t.render()), (n) => n.type === 'button' && walkText(n) === 'Usar este')[0].props.onClick();
    assert.equal(t.parent.cloud, 'cloud-2');
    tree = t.chooseRemote('rp-1');
    assert.equal(t.parent.cloud, 'cloud-1', 'recalculado pelo novo console, nunca herdado');
    t.chooseRemote('');
    assert.equal(t.parent.cloud, '');
    assert.equal(t.parent.confirmed, false);
    assert.equal(t.cardOf(t.render()), undefined);
  });
}

for (const scope of ['admin', 'owner']) {
  test(`card 362 (${scope}): mesmo aparelho físico + nome diferente restaura sozinho (só estado, sem diálogo/checkbox)`, async () => {
    const t = setup({ scope, cloudOptions: [copt('PS5-481', 'cloud-481', { previously_linked_on_hardware: true }), copt('PS5 Outro', 'cloud-9')] });
    await t.query();
    let tree = t.chooseRemote('rp-1');
    assert.equal(t.parent.cloud, 'cloud-481');
    assert.equal(t.parent.confirmed, true);
    const card = t.cardOf(tree);
    assert.equal(t.interactive(card).length, 0);
    assert.match(walkText(card), /PS5-481\s+— vínculo anterior deste aparelho; será restaurado\s+automaticamente ao salvar/);
    assert.equal(t.dialogOf(tree), undefined);
    assert.deepEqual({ ...cloud.unifiedCloudFields({ optionId: t.parent.cloud, confirmed: t.parent.confirmed }) },
      { ps5_cloud_option_id: 'cloud-481', ps5_cloud_confirmed: true });
    // trocar de console Remote Play sem correspondência (e não explícito) limpa; limpar seleção limpa
    t.chooseRemote('');
    assert.equal(t.parent.cloud, '');
    assert.equal(t.parent.confirmed, false);
  });

  test(`card 362 (${scope}): aparelho diferente (sem flag do servidor) e nome diferente NÃO restaura`, async () => {
    const t = setup({ scope, cloudOptions: [copt('PS5-481', 'cloud-481'), copt('PS5 Outro', 'cloud-9')] });
    await t.query();
    const tree = t.chooseRemote('rp-1');
    assert.equal(t.parent.cloud, '');
    assert.equal(t.parent.confirmed, false);
    assert.deepEqual(findAll(t.cardOf(tree), (n) => n.type === 'button').map(walkText), ['Usar outro console Cloud']);
  });
}

test('card 362: restauração por aparelho exige escolha explícita, opção única, utilizável e não duplicada; nome igual tem prioridade', () => {
  const hw = (name, id, extra = {}) => copt(name, id, { previously_linked_on_hardware: true, ...extra });
  const r = (name, options, explicit = true) => cloud.resolveCloudAutoSelection({ remoteName: name, explicitRemoteChoice: explicit, options });
  assert.deepEqual({ ...r('PS5 Sala', [hw('PS5-481', 'a')]) }, { optionId: 'a', confirmed: true, auto: true });
  assert.equal(r('PS5 Sala', [hw('PS5-481', 'a')], false), null, 'sem escolha explícita não restaura');
  assert.equal(r('', [hw('PS5-481', 'a')]), null, 'sem nome do console escolhido não restaura');
  assert.equal(r('PS5 Sala', [hw('PS5-481', null)]), null, 'opção inutilizável');
  assert.equal(r('PS5 Sala', [hw('A', 'a', { duplicate_name: true })]), null);
  assert.equal(r('PS5 Sala', [hw('A', 'a'), hw('B', 'b')]), null, 'ambíguo');
  assert.deepEqual({ ...r('PS5 Sala', [hw('PS5-481', 'a'), copt('PS5 Sala', 'b')]) }, { optionId: 'b', confirmed: true, auto: true });
});

test('card 362: nenhum checkbox de confirmação Cloud nos componentes', () => {
  for (const f of ['NativeConnection.tsx', 'Ps5CloudBinding.tsx']) {
    const src = fs.readFileSync(path.join(__dirname, '../src/components', f), 'utf8');
    assert.doesNotMatch(src, /type="checkbox"\s*\n?\s*checked=\{(cloudConfirmed|confirmed)\}/);
    assert.doesNotMatch(src, /Confirmo (explicitamente )?que/);
  }
});
