const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const page = () => fs.readFileSync(path.join(__dirname, '..', 'src', 'app/como-funciona/page.tsx'), 'utf8');

test('R1: passo 2 fala em minutos, não em pacote', () => {
  assert.doesNotMatch(page(), /pacote/i);
  assert.match(page(), /mínimo de 10/);
});
