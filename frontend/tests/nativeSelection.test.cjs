const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

// Executa a função pura sem exigir instalação do runtime Next/React.
const source = fs.readFileSync(require('node:path').join(__dirname, '../src/components/NativeConnection.tsx'), 'utf8');
const code = source.slice(source.indexOf('export function nativePayload('), source.indexOf('/** Formulário comum'))
  .replace('export ', '').replace('platform: string, values: Values, option: string', 'platform, values, option');
const context = {};
vm.runInNewContext(code, context);
const saved = { network_route: 'internet_psn', ps5_selection_id: 'opaque-reference', ps5_display_name: 'Sala', psn_device_uid: 'private' };

test('salvar PS5 reaberto sem consultar mantém referência e remove metadados de exibição', () => {
  const payload = context.nativePayload('PS5', saved, '');
  assert.equal(payload.ps5_selection_id, 'opaque-reference');
  assert.equal(payload.ps5_option_id, undefined);
  assert.equal(payload.ps5_display_name, undefined);
  assert.equal(payload.psn_device_uid, undefined);
});
test('nova opção substitui referência; rota LAN não envia seleção', () => {
  const payload = context.nativePayload('PS5', saved, 'new-option');
  assert.equal(payload.ps5_option_id, 'new-option');
  assert.equal(payload.ps5_selection_id, undefined);
  assert.equal(context.nativePayload('PS5', { ...saved, network_route: 'lan' }, '').ps5_selection_id, undefined);
});

function mountSelection() {
  let state;
  let changed;
  const hooks = { useState: initial => {
    if (state === undefined) state = initial;
    return [state, next => { state = typeof next === 'function' ? next(state) : next; changed = true; }];
  } };
  const hook = source.slice(source.indexOf('export function useNativeSelection('), source.indexOf('export function nativePayload('))
    .replace('export ', '').replace('context: string', 'context').replace('(option: string)', '(option)').replace(' as const', '');
  vm.runInNewContext(hook, hooks);
  return (...args) => {
    let result;
    do { changed = false; result = hooks.useNativeSelection(...args); } while (changed);
    return result;
  };
}
test('reabrir restaura a referência salva, sem opção temporária', () => {
  const read = mountSelection();
  const [option, , selection] = read('console/PSN/account', 'saved');
  assert.equal(option, '');
  assert.equal(selection, 'saved');
});
test('carregamento assíncrono restaura a seleção', () => {
  const read = mountSelection();
  read('console/LAN/', '', 'console/PSN/account');
  assert.equal(read('console/PSN/account', 'saved', 'console/PSN/account')[2], 'saved');
});
for (const changed of ['console/LAN/account', 'console/PSN/other-account', 'other-console/PSN/account']) {
  test(`mudança invalida seleção e opção, inclusive ao voltar: ${changed}`, () => {
    const read = mountSelection();
    const original = 'console/PSN/account';
    read(original, 'saved', original)[1]('temporary');
    const result = read(changed, 'saved', original);
    assert.equal(result[0], '');
    assert.equal(result[2], '');
    assert.equal(read(original, 'saved', original)[2], '');
  });
}
