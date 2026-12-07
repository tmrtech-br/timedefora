const test = require('node:test');
const assert = require('node:assert/strict');

async function loadHelpers() {
  return import('../src/lib/digitCode.mjs');
}

test('digitar sequencial (6 digitos) avanca foco e ignora nao-digitos', async () => {
  const { toSlots, applyInputChange, fromSlots } = await loadHelpers();
  let slots = toSlots('', 6);

  const nonDigit = applyInputChange(slots, 0, 'a');
  assert.equal(fromSlots(nonDigit.slots), '');
  assert.equal(nonDigit.focusIndex, 0);

  let focus = 0;
  for (const ch of ['4', '8', '1', '5', '1', '6']) {
    const res = applyInputChange(slots, focus, ch);
    slots = res.slots;
    focus = res.focusIndex;
  }

  assert.deepEqual(slots, ['4', '8', '1', '5', '1', '6']);
  assert.equal(fromSlots(slots), '481516');
  assert.equal(focus, 5);
});

test('apagar no meio preserva os digitos seguintes e volta ao apagar caixa vazia', async () => {
  const { toSlots, applyBackspace, applyInputChange, fromSlots } = await loadHelpers();
  let slots = toSlots('123456', 6);

  // Backspace na caixa 2 (com '3'): limpa a caixa 2 sem deslocar '4','5','6'
  const first = applyBackspace(slots, 2);
  assert.deepEqual(first.slots, ['1', '2', '', '4', '5', '6']);
  assert.equal(first.focusIndex, 2);
  assert.equal(fromSlots(first.slots), '12456');

  // Segundo Backspace na caixa 2 (agora vazia): volta para caixa 1 e limpa '2'
  const second = applyBackspace(first.slots, first.focusIndex);
  assert.deepEqual(second.slots, ['1', '', '', '4', '5', '6']);
  assert.equal(second.focusIndex, 1);

  // Digitar '9' na caixa 1 preenche e avanca para caixa 2
  const refilled = applyInputChange(second.slots, second.focusIndex, '9');
  assert.deepEqual(refilled.slots, ['1', '9', '', '4', '5', '6']);
  assert.equal(refilled.focusIndex, 2);
});

test('colar 6 e 8 digitos distribui ignorando espacos, tracos e letras', async () => {
  const { toSlots, applyPaste, fromSlots } = await loadHelpers();

  const paste6 = applyPaste(toSlots('', 6), 0, ' 12-34a 56 ');
  assert.equal(paste6.accepted, true);
  assert.deepEqual(paste6.slots, ['1', '2', '3', '4', '5', '6']);
  assert.equal(fromSlots(paste6.slots), '123456');

  const paste8 = applyPaste(toSlots('', 8), 0, '9876-54 32');
  assert.equal(paste8.accepted, true);
  assert.deepEqual(paste8.slots, ['9', '8', '7', '6', '5', '4', '3', '2']);
  assert.equal(fromSlots(paste8.slots), '98765432');
});

test('colar invalido nao altera as caixas e retorna accepted=false', async () => {
  const { toSlots, applyPaste, fromSlots } = await loadHelpers();
  const initial = toSlots('123456', 6);

  const invalid = applyPaste(initial, 0, 'abc--- !@#');
  assert.equal(invalid.accepted, false);
  assert.deepEqual(invalid.slots, initial);
  assert.equal(fromSlots(invalid.slots), '123456');
});
