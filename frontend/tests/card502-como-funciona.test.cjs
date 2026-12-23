const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const page = () => fs.readFileSync(path.join(__dirname, '..', 'src', 'app/como-funciona/page.tsx'), 'utf8');

test('R1: passo 2 fala em minutos, não em pacote', () => {
  assert.doesNotMatch(page(), /pacote/i);
  assert.match(page(), /mínimo de 10/);
});

test('R2: preço por minuto com link para os jogos', () => {
  assert.match(page(), /A partir de <b>R\$ 1,00\/min<\/b>/);
  assert.match(page(), /href="\/jogos">Ver jogos e preços/);
});

test('R3: prazo de cancelamento resumido', () => {
  assert.match(page(), /pelo menos 120 minutos de antecedência/);
  assert.match(page(), /reembolso integral/);
});

test('R4: seção de aparelhos enxuta', () => {
  assert.doesNotMatch(page(), /DeviceArt|DEVICES/);
  assert.match(page(), /Jogue onde quiser/);
});

test('R30: linguagem do jogador', () => {
  assert.doesNotMatch(page(), /servidor/i);
});
