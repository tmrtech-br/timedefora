const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', 'src', file), 'utf8');
const page = () => read('app/jogos/[slug]/page.tsx');

test('C3: visitante tem o botão habilitado e vai para o cadastro', () => {
  assert.match(page(), /disabled=\{Boolean\(me\) && \(busy \|\|/);
  assert.match(page(), /if \(!me\) return router\.push\('\/cadastrar'\);/);
});
