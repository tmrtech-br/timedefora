const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');

function load(file, mocks = {}) {
  const context = { exports: {}, require: (name) => name in mocks ? mocks[name] : name === '@/components/busy/Busy' ? { BusyOverlay: () => null, BusyButton: 'button' } : require(name) };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText, context);
  return context.exports;
}
function hookHarness() {
  const slots = [];
  let cursor = 0;
  return {
    react: { ...React, useEffect() {}, useRef(initial) {
      const index = cursor++;
      return slots[index] ||= { current: initial };
    }, useState(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial;
      return [slots[index], (value) => { slots[index] = typeof value === 'function' ? value(slots[index]) : value; }];
    } },
    render(Component, props) { cursor = 0; return Component(props); },
  };
}
function findElement(tree, predicate) {
  if (Array.isArray(tree)) return tree.map((child) => findElement(child, predicate)).find(Boolean);
  if (!tree || typeof tree !== 'object') return undefined;
  if (predicate(tree)) return tree;
  return findElement(tree.props?.children, predicate);
}
const component = () => null;
const BusyOverlay = () => null;
const settle = () => new Promise(setImmediate);

// Card 506: as duas gravações do vínculo Cloud bloqueiam a tela e só o botão da ação gira.
for (const action of ['save', 'remove']) {
  test(`vínculo Cloud: ${action === 'save' ? 'confirmar' : 'remover'} bloqueia a tela enquanto grava`, async () => {
    const harness = hookHarness();
    let calls = 0;
    const hold = () => { calls += 1; return new Promise(() => {}); };
    const Component = load('components/Ps5CloudBinding.tsx', {
      react: harness.react,
      '@/components/ui': { Alert: component, Field: component, Modal: component, StatusPill: component, FieldHelp: component },
      '@/components/busy/Busy': { BusyButton: 'button', BusyOverlay },
      '@/components/owner/OwnerActionRecovery': { OwnerActionRecovery: component },
      '@/lib/api': { ApiError: Error, safeErrorMessage: String, post: async () => ({ options: [{ option_id: 'option', name: 'PS5' }] }), put: hold, del: hold },
      '@/lib/features': { useFeatures: () => ({ psapp_link_enabled: false }) },
      '@/lib/format': { dateTime: String },
      '@/lib/ps5Cloud': load('lib/ps5Cloud.ts'),
    }).default;
    const props = { scope: 'admin', consoleId: 'console', accountId: 'account', agentId: 'agent',
      summary: action === 'remove' ? { status: 'proposed' } : null, onChanged() {} };
    const render = () => harness.render(Component, props);
    const button = (label) => findElement(render(), (el) => el.type === 'button' && el.props.children === label);
    const overlay = () => findElement(render(), (el) => el.type === BusyOverlay);
    assert.equal(overlay().props.active, false);
    if (action === 'save') {
      button('Consultar PS5 no PlayStation App').props.onClick();
      await settle();
      findElement(render(), (el) => el.type === 'select').props.onChange({ target: { value: 'option' } });
      button('Confirmar vínculo Cloud').props.onClick();
    } else {
      button('Remover vínculo Cloud').props.onClick();
      findElement(render(), (el) => el.type === 'textarea').props.onChange({ target: { value: 'Motivo de teste' } });
      button('Confirmar remoção').props.onClick();
    }
    const label = action === 'save' ? 'Confirmar vínculo Cloud' : 'Confirmar remoção';
    assert.equal(overlay().props.active, true);
    assert.equal(overlay().props.level, 3);
    assert.equal(button(label).props.busy, true);
    assert.equal(button(label).props.disabled, true);
    button(label).props.onClick();   // segundo clique não repete o pedido
    assert.equal(calls, 1);
  });
}
