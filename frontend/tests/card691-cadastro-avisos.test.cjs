const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const jsx = (type, props) => ({ type, props });
const runtime = { jsx, jsxs: jsx, Fragment: 'Fragment' };

function transpile(relPath) {
  const source = fs.readFileSync(path.join(__dirname, '../src', relPath), 'utf8');
  return ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
}

function load(relPath, imports = {}, globals = {}) {
  const empty = new Proxy({ __esModule: true, default: 'Component' }, { get: (obj, key) => obj[key] ?? key });
  const context = {
    exports: {}, Set, Map, Math, Date,
    ...globals,
    require: (name) => (name in imports ? imports[name] : name === 'react/jsx-runtime' ? runtime : empty),
  };
  vm.runInNewContext(transpile(relPath), context);
  return context.exports;
}

function nodes(tree) {
  if (Array.isArray(tree)) return tree.flatMap(nodes);
  if (!tree || typeof tree !== 'object') return [];
  return [tree, ...nodes(tree.props?.children)];
}

function text(tree) {
  if (Array.isArray(tree)) return tree.map(text).join('');
  if (tree === null || tree === undefined || typeof tree === 'boolean') return '';
  return typeof tree === 'object' ? text(tree.props?.children) : String(tree);
}

function makeHarness() {
  const states = [];
  const effects = [];
  const cleanups = [];
  let stateIndex = 0;
  let effectIndex = 0;
  let nextTimerId = 1;
  const intervals = new Map();

  const timers = {
    setInterval(fn, ms) {
      const id = nextTimerId++;
      intervals.set(id, { fn, ms });
      return id;
    },
    clearInterval(id) {
      intervals.delete(id);
    },
    tick(times = 1) {
      for (let i = 0; i < times; i++) {
        for (const entry of Array.from(intervals.values())) {
          entry.fn();
        }
      }
    },
    activeCount() {
      return intervals.size;
    },
  };

  const react = {
    useId: () => 'id-1',
    useState(initial) {
      const idx = stateIndex++;
      if (!(idx in states)) states[idx] = typeof initial === 'function' ? initial() : initial;
      const setState = (next) => {
        states[idx] = typeof next === 'function' ? next(states[idx]) : next;
      };
      return [states[idx], setState];
    },
    useEffect(fn, deps) {
      const idx = effectIndex++;
      const prev = effects[idx];
      const changed = !prev || !deps || !prev.deps || deps.some((d, i) => d !== prev.deps[i]);
      if (changed) {
        if (cleanups[idx]) cleanups[idx]();
        cleanups[idx] = fn() || null;
        effects[idx] = { deps };
      }
    },
  };

  return {
    react,
    timers,
    render(fn) {
      stateIndex = 0;
      effectIndex = 0;
      return fn();
    },
    unmount() {
      for (let i = 0; i < cleanups.length; i++) {
        if (cleanups[i]) cleanups[i]();
        cleanups[i] = null;
      }
    },
  };
}

test('691: hook compartilhado useCooldown conta regressivamente 5..0, limpa timer e reinicia ao reativar', () => {
  const h = makeHarness();
  const mod = load('lib/useCooldown.ts', { react: h.react }, {
    setInterval: h.timers.setInterval,
    clearInterval: h.timers.clearInterval,
  });

  assert.equal(mod.NOTICE_COOLDOWN_SECONDS, 5);
  assert.equal(mod.cooldownLabel('Entendi', 5), 'Entendi (5 s)');
  assert.equal(mod.cooldownLabel('Entendi', 0), 'Entendi');
  assert.deepEqual({ ...mod.COOLDOWN_LIVE_PROPS }, {
    className: 'sr-only',
    role: 'status',
    'aria-live': 'polite',
    'aria-atomic': true,
  });
  assert.equal(mod.cooldownAnnouncement('Entendi', 5), 'Entendi disponível em 5 segundos.');
  assert.equal(mod.cooldownAnnouncement('Entendi', 1), 'Entendi disponível em 1 segundo.');
  assert.equal(mod.cooldownAnnouncement('Entendi', 0), 'Entendi disponível.');
  assert.equal(mod.cooldownAnnouncement('Entendi', 0, false), 'Contagem regressiva concluída.');

  assert.equal(h.render(() => mod.useCooldown(5, true)), 5);
  assert.equal(h.timers.activeCount(), 1);

  h.timers.tick(1);
  assert.equal(h.render(() => mod.useCooldown(5, true)), 4);
  h.timers.tick(3);
  assert.equal(h.render(() => mod.useCooldown(5, true)), 1);
  h.timers.tick(1);
  assert.equal(h.render(() => mod.useCooldown(5, true)), 0);
  assert.equal(h.timers.activeCount(), 0);

  // Desativar zera e não agenda timer; reativar reinicia imediatamente em 5s
  assert.equal(h.render(() => mod.useCooldown(5, false)), 0);
  assert.equal(h.timers.activeCount(), 0);
  assert.equal(h.render(() => mod.useCooldown(5, true)), 5);
  assert.equal(h.timers.activeCount(), 1);

  h.unmount();
  assert.equal(h.timers.activeCount(), 0);
});

test('691: PayoutModal mantém cards e status + item lado a lado em telas largas, empilhando em 390 px, com cooldown de 5s', () => {
  const css = fs.readFileSync(path.join(__dirname, '../src/components/owner/PayoutGate.module.css'), 'utf8');
  assert.match(css, /\.cols\s*\{[^}]*grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)/);
  assert.match(css, /\.missingItem\s*\{[^}]*display:\s*grid;[^}]*grid-template-columns:\s*auto\s+minmax\(0,\s*1fr\)/);
  const mediaBlock = css.match(/@media\s*\(max-width:\s*820px\)\s*\{[\s\S]*?\n\}/)?.[0] ?? '';
  assert.match(mediaBlock, /\.cols\s*\{\s*grid-template-columns:\s*minmax\(0,\s*1fr\)/);
  assert.match(mediaBlock, /\.missingItem\s*\{\s*grid-template-columns:\s*minmax\(0,\s*1fr\)/);

  const h = makeHarness();
  const cooldown = load('lib/useCooldown.ts', { react: h.react }, {
    setInterval: h.timers.setInterval,
    clearInterval: h.timers.clearInterval,
  });
  const styles = {
    intro: 'intro', cols: 'cols', col: 'col', warn: 'warn', icon: 'icon',
    missing: 'missing', missingItem: 'missingItem', status: 'status', missingDetail: 'missingDetail',
    foot: 'foot', close: 'close',
  };
  const { PayoutModal } = load('components/owner/PayoutGate.tsx', {
    react: h.react,
    './PayoutGate.module.css': { __esModule: true, default: styles },
    '@/lib/hooks': { useApi: () => ({ data: null, loading: false, error: null, reload() {} }) },
    '@/lib/useCooldown': cooldown,
  });

  const props = {
    missing: [{ name: 'Chave Pix', status: 'Falta', text: 'É a chave que recebe o dinheiro do aluguel.' }],
    onClose() {},
    onAccept() {},
  };

  let tree = h.render(() => PayoutModal(props));
  let item = nodes(tree).find((n) => n.type === 'li');
  assert.equal(item.props.className, 'missingItem');
  let btn = nodes(tree).find((n) => n.type === 'button');
  let live = nodes(tree).find((n) => n.props?.['aria-live'] === 'polite');
  assert.equal(btn.props.disabled, true);
  assert.equal(text(btn), 'Entendi (5 s)');
  assert.equal(live.props.className, 'sr-only');
  assert.equal(live.props.role, 'status');
  assert.equal(live.props['aria-atomic'], true);
  assert.equal(text(live), 'Entendi disponível em 5 segundos.');

  h.timers.tick(5);
  tree = h.render(() => PayoutModal(props));
  btn = nodes(tree).find((n) => n.type === 'button');
  live = nodes(tree).find((n) => n.props?.['aria-live'] === 'polite');
  assert.equal(btn.props.disabled, false);
  assert.equal(text(btn), 'Entendi');
  assert.equal(text(live), 'Entendi disponível.');
  h.unmount();
});

test('691: PsnSecondaryAccountNotice (2a) e cadastro da conta PSN (2b) compartilham o cooldown de 5s', () => {
  // 2a: PsnSecondaryAccountNotice
  const hNotice = makeHarness();
  const cooldownNotice = load('lib/useCooldown.ts', { react: hNotice.react }, {
    setInterval: hNotice.timers.setInterval,
    clearInterval: hNotice.timers.clearInterval,
  });
  const { default: PsnSecondaryAccountNotice } = load('components/owner/PsnSecondaryAccountNotice.tsx', {
    react: hNotice.react,
    './PsnSecondaryAccountNotice.module.css': { __esModule: true, default: {} },
    '@/lib/useCooldown': cooldownNotice,
  });

  let tree = hNotice.render(() => PsnSecondaryAccountNotice({ onAccept() {}, onClose() {} }));
  let btn = nodes(tree).find((n) => n.type === 'button');
  let live = nodes(tree).find((n) => n.props?.['aria-live'] === 'polite');
  assert.equal(btn.props.disabled, true);
  assert.equal(text(btn), 'Entendi (5 s)');
  assert.equal(live.props.className, 'sr-only');
  assert.equal(text(live), 'Entendi disponível em 5 segundos.');
  hNotice.timers.tick(5);
  tree = hNotice.render(() => PsnSecondaryAccountNotice({ onAccept() {}, onClose() {} }));
  btn = nodes(tree).find((n) => n.type === 'button');
  live = nodes(tree).find((n) => n.props?.['aria-live'] === 'polite');
  assert.equal(btn.props.disabled, false);
  assert.equal(text(btn), 'Entendi');
  assert.equal(text(live), 'Entendi disponível.');
  hNotice.unmount();

  // 2b: OwnerPsn -> NewPsnAccountForm (botão Cadastrar conta PSN)
  const ownerPsnSource = fs.readFileSync(path.join(__dirname, '../src/components/owner/OwnerPsn.tsx'), 'utf8');
  assert.match(ownerPsnSource, /from '@\/lib\/useCooldown'/);
  assert.match(ownerPsnSource, /disabled=\{busy \|\| remaining > 0\}/);
  assert.match(ownerPsnSource, /cooldownLabel\('Cadastrar conta PSN', remaining\)/);
  assert.match(ownerPsnSource, /\.\.\.COOLDOWN_LIVE_PROPS/);
  assert.match(ownerPsnSource, /cooldownAnnouncement\('Cadastrar conta PSN', remaining\)/);
  assert.match(ownerPsnSource, /if \(busy \|\| remaining > 0\) return;/);
});

test('691: ConsoleStateGuide (2c) exige marcar o switch e aguardar 5s para liberar a confirmação', () => {
  const h = makeHarness();
  const cooldown = load('lib/useCooldown.ts', { react: h.react }, {
    setInterval: h.timers.setInterval,
    clearInterval: h.timers.clearInterval,
  });
  const { default: ConsoleStateGuide } = load('components/owner/ConsoleStateGuide.tsx', {
    react: h.react,
    '@/lib/useCooldown': cooldown,
    '@/app/configuracoes/settings.module.css': { __esModule: true, default: { switchRow: 'sr', toggle: 'tg' } },
  });

  let acks = 0;
  const props = { acknowledged: false, onAcknowledge: () => { acks++; }, platformCode: 'PS5', confirmLabel: 'Entendi, testar a conexão' };

  // Fechado: sem timer ativo
  let tree = h.render(() => ConsoleStateGuide(props));
  assert.equal(h.timers.activeCount(), 0);

  // Abrir modal
  const trigger = nodes(tree).find((n) => n.type === 'button');
  trigger.props.onClick();
  tree = h.render(() => ConsoleStateGuide(props));
  assert.equal(h.timers.activeCount(), 1);

  // Marcar o switch durante cooldown -> botão ainda desabilitado e clique bloqueado
  const toggle = nodes(tree).find((n) => n.type === 'input');
  toggle.props.onChange({ target: { checked: true } });
  tree = h.render(() => ConsoleStateGuide(props));
  let confirmBtn = nodes(tree).find((n) => n.type === 'button' && text(n).startsWith('Entendi, testar a conexão'));
  let live = nodes(tree).find((n) => n.props?.['aria-live'] === 'polite');
  assert.equal(confirmBtn.props.disabled, true);
  assert.equal(text(confirmBtn), 'Entendi, testar a conexão (5 s)');
  assert.equal(live.props.className, 'sr-only');
  assert.equal(text(live), 'Entendi, testar a conexão disponível em 5 segundos.');
  confirmBtn.props.onClick();
  assert.equal(acks, 0);

  // Após 5 s com switch marcado -> habilita e confirma
  h.timers.tick(5);
  tree = h.render(() => ConsoleStateGuide(props));
  confirmBtn = nodes(tree).find((n) => n.type === 'button' && text(n).startsWith('Entendi, testar a conexão'));
  live = nodes(tree).find((n) => n.props?.['aria-live'] === 'polite');
  assert.equal(confirmBtn.props.disabled, false);
  assert.equal(text(confirmBtn), 'Entendi, testar a conexão');
  assert.equal(text(live), 'Entendi, testar a conexão disponível.');
  confirmBtn.props.onClick();
  assert.equal(acks, 1);
  h.unmount();
});

test('691: passo 9 oculta Encontrar o console, Pareamento e Latência quando not_available e preserva verificações reais', () => {
  const { visibleOwnerDiagnosticResults } = load('components/OwnerReviewPanel.tsx');
  const fullRun = [
    { test_type: 'discover', result: 'not_available', message: 'A localização faz parte da conexão.' },
    { test_type: 'pair', result: 'not_available', message: 'Pareamento manual exige código.' },
    { test_type: 'psn_auth', result: 'passed', message: 'OK' },
    { test_type: 'connection', result: 'passed', message: 'OK' },
    { test_type: 'video_audio', result: 'passed', message: 'OK' },
    { test_type: 'controls', result: 'passed', message: 'OK' },
    { test_type: 'heartbeat', result: 'passed', message: 'OK' },
    { test_type: 'latency', result: 'not_available', message: 'Sem medição.' },
  ];

  const visible = visibleOwnerDiagnosticResults(fullRun);
  assert.deepEqual(
    visible.map((r) => r.test_type),
    ['psn_auth', 'connection', 'video_audio', 'controls', 'heartbeat'],
  );

  // Verificação real que falhou ou ficou indisponível não é ocultada
  const withRealIssues = [
    { test_type: 'psn_auth', result: 'not_available', message: 'Sem permissão' },
    { test_type: 'connection', result: 'failed', message: 'Falhou' },
    { test_type: 'video_audio', result: 'not_available', message: 'Bloqueado' },
    { test_type: 'controls', result: 'not_available', message: 'Bloqueado' },
    { test_type: 'heartbeat', result: 'failed', message: 'Agente offline' },
    { test_type: 'discover', result: 'failed', message: 'Falha inesperada' },
  ];
  assert.deepEqual(
    visibleOwnerDiagnosticResults(withRealIssues).map((r) => r.test_type),
    ['psn_auth', 'connection', 'video_audio', 'controls', 'heartbeat', 'discover'],
  );
});
