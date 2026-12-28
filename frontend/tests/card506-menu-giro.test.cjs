// Card 506, ponto 3: o giro do menu "•••" dura ao menos 300 ms, sem segurar a ação nem o botão.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const jsx = (type, props) => ({ type, props });

// Menu com relógio controlado: efeitos só rodam quando as dependências mudam, como no React.
function mount() {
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
  const src = fs.readFileSync(path.join(__dirname, '..', 'src', 'components', 'admin', 'common.tsx'), 'utf8');
  vm.runInNewContext(ts.transpileModule(src, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX } }).outputText, context);

  let props;
  const run = () => {
    s = r = e = 0; pending = [];
    const tree = context.exports.DropdownActions(props);
    pending.forEach((effect) => effect());
    return tree;
  };
  return {
    render(next) { props = next ?? props; run(); const [button, spinner] = run().props.children; return { button, spinning: Boolean(spinner) }; },
    advance(ms) {
      now += ms;
      for (const [id, t] of [...timers]) if (t.at <= now) { timers.delete(id); t.fn(); }
    },
  };
}

const actions = [{ id: 'view', label: 'Ver', execute: () => {} }];

test('resposta rápida: botão liberado na hora e giro completa 300 ms', () => {
  const menu = mount();
  assert.equal(menu.render({ actions }).spinning, false);
  assert.equal(menu.render({ actions, loading: true }).spinning, true);
  menu.advance(40);
  const done = menu.render({ actions, loading: false });
  assert.equal(done.button.props.disabled, false);
  assert.equal(done.button.props['aria-busy'], undefined);
  assert.equal(done.spinning, true);
  menu.advance(259);
  assert.equal(menu.render().spinning, true);
  menu.advance(1);
  assert.equal(menu.render().spinning, false);
});

test('resposta lenta: o giro some junto com a resposta', () => {
  const menu = mount();
  menu.render({ actions, loading: true });
  menu.advance(2000);
  menu.render({ actions, loading: false });
  menu.advance(0);
  assert.equal(menu.render().spinning, false);
});

test('nova ação antes dos 300 ms reinicia a contagem', () => {
  const menu = mount();
  menu.render({ actions, loading: true });
  menu.advance(100);
  menu.render({ actions, loading: false });
  menu.render({ actions, loading: true });
  menu.advance(250);
  assert.equal(menu.render().spinning, true);
  menu.render({ actions, loading: false });
  menu.advance(49);
  assert.equal(menu.render().spinning, true);
  menu.advance(1);
  assert.equal(menu.render().spinning, false);
});
