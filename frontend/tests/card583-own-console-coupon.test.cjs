const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const root = path.join(__dirname, '..', '..');
const couponsSrc = fs.readFileSync(path.join(root, 'frontend', 'src', 'components', 'admin', 'Coupons.tsx'), 'utf8');
const streamersSrc = fs.readFileSync(path.join(root, 'frontend', 'src', 'components', 'admin', 'Streamers.tsx'), 'utf8');
const labelsSrc = fs.readFileSync(path.join(root, 'frontend', 'src', 'lib', 'permissionsLabels.ts'), 'utf8');

const jsx = (type, props) => ({ type, props: props ?? {} });
const jsxRuntime = { jsx, jsxs: jsx, Fragment: Symbol('Fragment') };

function walk(node, visit) {
  if (!node || typeof node !== 'object') return;
  if (Array.isArray(node)) {
    for (const child of node) walk(child, visit);
    return;
  }
  visit(node);
  if (node.props && 'children' in node.props) walk(node.props.children, visit);
}

function collectText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(collectText).join(' ');
  if (typeof node === 'object' && node.props && 'children' in node.props) return collectText(node.props.children);
  return '';
}

function renderConsoleCheckModal({ consolesState, busy = false, initialConsoleId = '', initialResult = null, onGet }) {
  const modalPath = path.join(root, 'frontend', 'src', 'components', 'admin', 'ConsoleCheckModal.tsx');
  const src = fs.readFileSync(modalPath, 'utf8');
  const states = [initialConsoleId, initialResult];
  let idx = 0;
  const reactStub = {
    useState(init) {
      const i = idx++;
      if (!(i in states)) states[i] = typeof init === 'function' ? init() : init;
      return [states[i], (v) => { states[i] = typeof v === 'function' ? v(states[i]) : v; }];
    },
  };
  const compiled = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const mod = { exports: {} };
  const req = (spec) => ({
    react: reactStub,
    'react/jsx-runtime': jsxRuntime,
    '@/components/busy/Busy': { BusyButton: 'BusyButton' },
    '@/components/ui': { Alert: 'Alert', Field: 'Field', Modal: 'Modal' },
    '@/lib/api': { get: onGet ?? (async () => ({})) },
    '@/lib/hooks': { useApi: () => consolesState },
    './common': { useAction: () => ({ run: (fn) => fn(), msg: null, busy }) },
  }[spec]);
  vm.runInNewContext(compiled, { exports: mod.exports, module: mod, require: req });
  const Component = mod.exports.default;
  const render = () => {
    idx = 0;
    return Component({ title: 'Testar cupom FULANA10 em console', path: '/admin/coupons/c1/console-check', hint: 'Hint', onClose: () => {} });
  };
  return { render, states };
}

test('Card 583 (B3): Coupons oculta Testar em console para cupom comum e exibe para cupom de parceria', () => {
  assert.match(couponsSrc, /r\.streamer_id\s*\?\s*\[\{\s*id:\s*'check-console'/);
  assert.match(couponsSrc, /ConsoleCheckModal/);
  assert.match(streamersSrc, /ConsoleCheckModal/);
  assert.match(streamersSrc, /owner_match_labels/);
  assert.match(labelsSrc, /'GET \/admin\/coupons\/\{cid\}\/console-check':/);
  assert.match(labelsSrc, /'GET \/admin\/streamers\/\{sid\}\/console-check':/);
});

test('Card 583 (B6): ConsoleCheckModal mostra estado de carregamento e desabilita o select', () => {
  const { render } = renderConsoleCheckModal({ consolesState: { data: null, error: null, loading: true } });
  const tree = render();
  let selectNode = null;
  walk(tree, (n) => { if (n.type === 'select') selectNode = n; });
  assert.ok(selectNode, 'select deve existir');
  assert.equal(selectNode.props.disabled, true);
  assert.match(collectText(selectNode), /Carregando consoles/);
});

test('Card 583 (B5): ConsoleCheckModal trata 403 de /admin/consoles com mensagem clara', () => {
  const { render } = renderConsoleCheckModal({
    consolesState: { data: null, error: { status: 403, message: 'Você não tem permissão para esta ação.' }, loading: false },
  });
  const tree = render();
  const alerts = [];
  let selectNode = null;
  walk(tree, (n) => {
    if (n.type === 'Alert') alerts.push(n);
    if (n.type === 'select') selectNode = n;
  });
  assert.equal(selectNode.props.disabled, true);
  assert.ok(alerts.some((a) => /Consoles/.test(collectText(a)) && /permiss/i.test(collectText(a))),
    `esperava alerta claro de 403, veio: ${alerts.map(collectText).join(' | ')}`);
});

test('Card 583 (B4): ConsoleCheckModal desabilita select durante consulta e exibe console_code no resultado', async () => {
  const consoles = [{ id: 'con1', code: 'PS5-01', name: 'PS5 Sala 1' }];
  // Durante a consulta (busy=true), select fica desabilitado.
  const during = renderConsoleCheckModal({
    consolesState: { data: consoles, error: null, loading: false },
    busy: true,
    initialConsoleId: 'con1',
  });
  let selectDuring = null;
  walk(during.render(), (n) => { if (n.type === 'select') selectDuring = n; });
  assert.equal(selectDuring.props.disabled, true);

  // Ao receber resultado, exibe console_code e texto B3 (sem "permitido").
  const after = renderConsoleCheckModal({
    consolesState: { data: consoles, error: null, loading: false },
    busy: false,
    initialConsoleId: 'con1',
    initialResult: {
      console_code: 'PS5-01',
      console_name: 'PS5 Sala 1',
      blocked: false,
      subcode: null,
      reasons: [],
      reason_labels: [],
      detail: 'Sem bloqueio por coincidência de proprietário.',
    },
  });
  const alerts = [];
  walk(after.render(), (n) => { if (n.type === 'Alert') alerts.push(collectText(n)); });
  assert.ok(alerts.some((t) => t.includes('PS5-01') && t.includes('Sem bloqueio por coincidência de proprietário.')),
    `resultado deve mostrar console_code e detail B3, veio: ${alerts.join(' | ')}`);
});

test('Card 583 (Baixa 8B): Streamers limpa matchNotice ao excluir ou trocar de ficha/filtro', () => {
  const clearCalls = (streamersSrc.match(/setMatchNotice\(null\)/g) ?? []).length;
  assert.ok(clearCalls >= 6, `esperava limpeza de matchNotice em excluir/ver/editar/novo/filtros, encontrei ${clearCalls}`);
});
