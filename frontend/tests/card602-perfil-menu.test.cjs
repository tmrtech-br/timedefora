// Card 602: foto/ícone do perfil centralizado a 390 px e loading centralizado no botão ••• compartilhado.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const srcDir = path.join(__dirname, '..', 'src');
const read = (rel) => fs.readFileSync(path.join(srcDir, rel), 'utf8');
const jsx = (type, props) => ({ type, props });

function mountDropdown() {
  const states = [], refs = [], effects = [], timers = new Map();
  let s = 0, r = 0, e = 0, now = 1000, nextTimer = 1, pending = [];
  const react = {
    useState(initial) { const i = s++; if (!(i in states)) states[i] = initial; return [states[i], (v) => { states[i] = v; }]; },
    useRef(initial) { const i = r++; refs[i] ??= { current: initial }; return refs[i]; },
    useEffect(fn, deps) {
      const i = e++, old = effects[i];
      if (!old || !deps || deps.some((d, n) => d !== old.deps[n])) pending.push(() => {
        old?.cleanup?.();
        effects[i] = { deps, cleanup: fn() };
      });
    },
  };
  const context = {
    exports: {}, Promise, Date: { now: () => now }, document: { body: {} },
    window: { setTimeout: (fn, ms) => { timers.set(nextTimer, { fn, at: now + ms }); return nextTimer++; }, clearTimeout: (id) => timers.delete(id) },
    require: (name) => ({ react, 'react-dom': {}, 'react/jsx-runtime': { jsx, jsxs: jsx }, '@/components/ui': {}, '@/lib/api': {},
      '@/components/busy/Busy': {}, 'next/link': {}, '@/components/ResponsiveTable.module.css': {} })[name],
  };
  const src = read('components/admin/common.tsx');
  vm.runInNewContext(ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX } }).outputText, context);

  let props;
  const run = () => {
    s = r = e = 0; pending = [];
    const tree = context.exports.DropdownActions(props);
    pending.forEach((effect) => effect());
    return tree;
  };
  return {
    render(next) {
      props = next ?? props;
      run();
      return run();
    },
    advance(ms) {
      now += ms;
      for (const [id, t] of [...timers]) if (t.at <= now) { timers.delete(id); t.fn(); }
    },
  };
}

test('Card 602 (1): barra superior a 390 px centraliza a foto/inicial do perfil em alvo quadrado de 44 px', () => {
  const designCss = read('app/design.css');
  // Card 605 estendeu o bloco compacto de 430 px para 480 px (mantendo cobertura integral de 390 px).
  const blockMatch = designCss.match(/@media\s*\(max-width:\s*480px\)\s*\{([\s\S]*?)\n\}/);
  assert.ok(blockMatch, 'bloco @media (max-width: 480px) deve existir em design.css para cobrir 390 px e 440 px em qualquer aparelho');
  const block = blockMatch[1];

  assert.match(block, /\.topbar\s+\.account\s+\.user-chip\s*\{[^}]*min-width:\s*44px/);
  assert.match(block, /\.topbar\s+\.account\s+\.user-chip\s*\{[^}]*min-height:\s*44px/);
  assert.match(block, /\.topbar\s+\.account\s+\.user-chip\s*\{[^}]*padding:\s*3px/);
  assert.match(block, /\.topbar\s+\.account\s+\.user-chip\s*\{[^}]*gap:\s*0/);
  assert.match(block, /\.topbar\s+\.account\s+\.user-chip\s*\{[^}]*justify-content:\s*center/);
  assert.match(block, /\.topbar\s+\.account\s+\.user-chip\s*>\s*span:not\(\.avatar\)\s*\{\s*display:\s*none;\s*\}/);

  const narrowBrand = designCss.match(/@media\s*\(max-width:\s*384px\)\s*\{([\s\S]*?)\n\}/);
  assert.ok(narrowBrand, 'bloco @media (max-width: 384px) deve cobrir 361-384 px (ex.: 375 px) sem estouro horizontal');
  assert.match(narrowBrand[1], /\.topbar\s+\.logo-text\s*\{\s*font-size:\s*19px;\s*\}/);

  const globalsCss = read('app/globals.css');
  assert.match(globalsCss, /\.avatar\s*\{[^}]*line-height:\s*1;/, '.avatar precisa de line-height: 1 para centralizar a inicial');
});

test('Card 602 (2): DropdownActions mantém .is-loading durante o giro mínimo de 300 ms e encapsula o rótulo para evitar sobreposição', () => {
  const menu = mountDropdown();
  const actions = [{ id: 'view', label: 'Ver', execute: () => {} }];

  const idle = menu.render({ actions });
  assert.equal(idle.props.className, 'dropdown-actions');
  const [idleBtn, idleIndicator] = idle.props.children;
  assert.equal(Boolean(idleIndicator), false);
  assert.equal(idleBtn.props.children.props.className, 'dropdown-actions-label');
  assert.equal(idleBtn.props.children.props['aria-hidden'], 'true');
  assert.equal(idleBtn.props.children.props.children, '•••');

  const withPlaceholder = menu.render({ actions, placeholder: 'Executar um teste…' });
  const [phBtn] = withPlaceholder.props.children;
  assert.equal(phBtn.props.children.props.className, 'dropdown-actions-label');
  assert.equal(phBtn.props.children.props['aria-hidden'], undefined);
  assert.equal(phBtn.props.children.props.children, 'Executar um teste…');

  const loading = menu.render({ actions, loading: true });
  assert.match(loading.props.className, /\bis-loading\b/);
  assert.equal(Boolean(loading.props.children[1]), true);

  menu.advance(40);
  const lingering = menu.render({ actions, loading: false });
  assert.match(lingering.props.className, /\bis-loading\b/, 'durante o giro mínimo de 300 ms o rótulo ••• deve continuar oculto');
  assert.equal(Boolean(lingering.props.children[1]), true);

  menu.advance(260);
  const finished = menu.render();
  assert.doesNotMatch(finished.props.className, /\bis-loading\b/);
  assert.equal(Boolean(finished.props.children[1]), false);
});

test('Card 602 (2): CSS de DropdownActions centraliza o spinner no botão ••• sem usar right: 9px nem sobrepor os pontos', () => {
  const adminCss = read('app/admin.css');
  const indicatorRule = adminCss.match(/\.dropdown-actions-indicator\s*\{([^}]*)\}/);
  assert.ok(indicatorRule, 'regra .dropdown-actions-indicator deve existir em admin.css');
  assert.match(indicatorRule[1], /inset:\s*0;/);
  assert.match(indicatorRule[1], /justify-content:\s*center;/);
  assert.match(indicatorRule[1], /align-items:\s*center;/);
  assert.doesNotMatch(indicatorRule[1], /right:\s*9px/);

  assert.match(
    adminCss,
    /\.dropdown-actions\.is-loading\s+\.dropdown-actions-label\s*\{[^}]*visibility:\s*hidden;/,
    'pontos ••• devem ficar com visibility: hidden durante o loading sem alterar a largura do botão',
  );
});
