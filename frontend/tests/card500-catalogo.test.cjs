const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', 'src', file), 'utf8');
const page = () => read('app/jogos/page.tsx');

test('D2: catálogo sem filtro de preço máximo', () => {
  assert.doesNotMatch(page(), /max_price_cents|Qualquer preço|Até R\$/);
});

test('S2: filtro de console vem das plataformas ativas', () => {
  assert.doesNotMatch(page(), /<option value="xbox">|<option value="nintendo">/);
  assert.match(page(), /filters\?\.platforms\.map\(\(p\) => p\.family\)/);
});
