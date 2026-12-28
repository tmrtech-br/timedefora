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

test('352: menu compartilhado mostra check verde/laranja também na etapa selecionada', () => {
  const { ConsoleSideMenu } = load('components/console-edit/ConsoleEditShell.tsx', { react });
  for (const warning of [false, true]) {
    const tree = ConsoleSideMenu({ items: [{ key: 'detect', title: 'Detectar jogo', group: 'Operação',
      icon: 'Icon', done: !warning, warning }], active: 'detect', vertical: true, onSelect() {} });
    const all = nodes(tree);
    const check = all.find((n) => n.props?.className?.startsWith('ce-check'));
    assert.ok(check);
    assert.equal(check.props.className.includes('warning'), warning);
    assert.equal(check.props['aria-label'], warning ? 'Há jogos sem reconhecimento' : 'Etapa concluída');
  }
});

test('352: wizard proprietário usa reconhecimento de todos e recarrega ao reconhecer', () => {
  for (const [total, recognized, done, warning] of [[2, 2, true, false], [2, 1, false, true], [2, 0, false, true], [0, 0, false, false]]) {
    let reloads = 0;
    const { default: OwnerRegistration } = load('components/owner/OwnerRegistration.tsx', {
      react,
      '@/components/busy/useActing': { useActing: () => ({ isActing: () => false, act: (_k, fn) => fn() }) },
      '@/lib/features': { useFeaturesState: () => ({ data: {}, loading: false }) },
      '@/lib/hooks': { useApi: () => ({ data: { status: 'approved', tests_validated: true,
        publication_games: { detection: { total_count: total, recognized_count: recognized } } },
      reload: async () => { reloads++; } }) },
      './registrationDraft': { DraftFieldsContext: { Provider: 'Provider' } },
    });
    const tree = OwnerRegistration({ initial: { id: 'c', name: 'Console', platform_code: 'PS5' },
      startAt: 9, records: [], accounts: [], draftKey: 'draft', reload() {}, reloadAccounts() {}, onSave() {} });
    const all = nodes(tree);
    const layout = all.find((n) => n.type === 'ConsoleEditLayout');
    const detection = layout.props.menu.props.items.find((item) => item.title === 'Detectar jogo');
    assert.equal(detection.done, done);
    assert.equal(detection.warning, warning);
    assert.equal(detection.disabled, false);
    const launch = all.find((n) => n.props?.base === '/owner/consoles/c');
    launch.props.onChange();
    assert.equal(reloads, 1);
  }
});

