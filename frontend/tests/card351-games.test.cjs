const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const jsx = (type, props) => ({ type, props });
const runtime = { jsx, jsxs: jsx, Fragment: 'Fragment' };
const empty = new Proxy({ __esModule: true, default: 'Componente' }, { get: (obj, key) => obj[key] ?? key });
function load(file, imports = {}, globals = {}) {
  const context = { exports: {}, Set, URL, AbortController, ...globals,
    require: (name) => imports[name] ?? (name === 'react/jsx-runtime' ? runtime : empty) };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText, context);
  return context.exports;
}
function nodes(tree) {
  if (Array.isArray(tree)) return tree.flatMap(nodes);
  if (!tree || typeof tree !== 'object') return [];
  return [tree, ...nodes(tree.props?.children)];
}
const react = { useEffect() {}, useId: () => 'id', useRef: (v) => ({ current: v }),
  useState: (v) => [typeof v === 'function' ? v() : v, () => {}] };

test('351: resposta tardia sem nome preserva cadastro manual completo e permite salvar', async () => {
  const autofill = load('lib/gameMetadataAutofill.ts');
  const registration = load('lib/installedGameRegistration.ts', { './gameMetadataAutofill': autofill });
  let release;
  const response = new Promise((resolve) => { release = resolve; });
  const effects = [], states = [], refs = [];
  let stateIndex = 0, refIndex = 0;
  const hooks = {
    useEffect: (fn) => effects.push(fn),
    useRef: (v) => refs[refIndex++] ?? (refs[refIndex - 1] = { current: v }),
    useState: (v) => {
      const i = stateIndex++;
      if (!(i in states)) states[i] = typeof v === 'function' ? v() : v;
      return [states[i], (next) => { states[i] = next; }];
    },
  };
  let saved;
  const { default: Modal } = load('components/admin/InstalledGameRegisterModal.tsx', {
    react: hooks,
    '@/lib/gameMetadataAutofill': autofill,
    '@/lib/installedGameRegistration': registration,
    '@/lib/api': { api: () => response, post: async (url, payload) => { saved = payload; } },
    './common': { useAction: () => ({ busy: false, run: (fn) => fn() }) },
    '@/components/busy/Busy': { BusyButton: 'button' }, '@/components/busy/useActing': { useActing: () => ({ act: (_key, task) => task() }) },
  }, { window: { setTimeout: () => 1, clearTimeout() {} } });
  const props = { code: 'PPSA00001', accountId: 'a', consoleId: 'c', existing: [], onDone() {}, onClose() {} };
  const tree = Modal(props);
  effects[0]();
  const fields = nodes(tree).find((n) => n.type === 'GameRegistrationFields');
  for (const [key, value] of Object.entries({ title: 'Jogo manual', slug: 'jogo-manual',
    short_description: 'Uma aventura.', description: 'Descrição informada manualmente.',
    cover_url: 'https://image.api.playstation.com/manual.jpg', genres: 'Ação' })) fields.props.set(key, value);
  release({ found: false });
  await new Promise(setImmediate);
  assert.equal(states[1].title, 'Jogo manual');
  assert.equal(states[1].description, 'Descrição informada manualmente.');
  stateIndex = refIndex = 0;
  const updated = Modal(props);
  const button = nodes(updated).find((n) => n.type === 'button' && n.props.type === 'submit');
  assert.equal(button.props.disabled, false);
  nodes(updated).find((n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
  await new Promise(setImmediate);
  assert.equal(saved.title, 'Jogo manual');
  assert.equal(saved.code, 'PPSA00001');
});

test('351: lista relê nomes pendentes e cancela o timer ao sair', () => {
  for (const pending of [true, false]) {
    const effects = [], timers = [], cleared = [];
    let reloads = 0;
    const { default: InstalledGames } = load('components/owner/InstalledGames.tsx', {
      '@/components/busy/useActing': { useActing: () => ({ act: (_key, task) => task() }) }, react: { ...react, useEffect: (fn) => effects.push(fn) },
      '@/components/admin/common': { useAction: () => ({ busy: false }) },
    }, { window: { setTimeout: (fn, ms) => { timers.push({ fn, ms }); return 1; },
      clearTimeout: (id) => cleared.push(id) } });
    InstalledGames({ inventory: { result: 'success', games: [], pending: [], metadata_pending: pending },
      consoleId: 'c', onRefreshed: () => { reloads++; } });
    const cleanups = effects.map((fn) => fn());
    assert.equal(timers.length, pending ? 1 : 0);
    if (pending) {
      assert.equal(timers[0].ms, 1500);
      timers[0].fn();
      assert.equal(reloads, 1);
      cleanups.forEach((fn) => fn?.());
      assert.deepEqual(cleared, [1]);
    }
  }
});

test('354: atualizações do formulário não adiam a releitura dos nomes', () => {
  const refs = [], effects = [], timers = [];
  let refIndex = 0, effectIndex = 0, oldCalls = 0, latestCalls = 0;
  const hooks = { ...react,
    useRef: (v) => refs[refIndex++] ?? (refs[refIndex - 1] = { current: v }),
    useEffect: (fn, deps) => {
      const index = effectIndex++;
      const previous = effects[index];
      if (!previous || deps.some((v, i) => !Object.is(v, previous.deps[i]))) {
        previous?.cleanup?.();
        effects[index] = { deps, cleanup: fn() };
      }
    },
  };
  const { default: InstalledGames } = load('components/owner/InstalledGames.tsx', {
    '@/components/busy/useActing': { useActing: () => ({ act: (_key, task) => task() }) }, react: hooks, '@/components/admin/common': { useAction: () => ({ busy: false }) },
  }, { window: { setTimeout: (fn) => { timers.push(fn); return timers.length; },
    clearTimeout: () => assert.fail('A mudança do callback não deve cancelar a consulta pendente') } });
  const inventory = { result: 'success', games: [], pending: [], metadata_pending: true };
  InstalledGames({ inventory, consoleId: 'c', onRefreshed: () => oldCalls++ });
  refIndex = effectIndex = 0;
  InstalledGames({ inventory, consoleId: 'c', onRefreshed: () => latestCalls++ });
  assert.equal(timers.length, 1);
  timers[0]();
  assert.equal(oldCalls, 0);
  assert.equal(latestCalls, 1);
});
