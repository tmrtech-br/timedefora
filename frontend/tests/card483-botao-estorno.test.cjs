const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const src = fs.readFileSync(path.join(__dirname, '..', 'src/components/admin/liveRefund.tsx'), 'utf8');

test('Card 483: botão não promete encerrar em 1 minuto antes da confirmação', () => {
  assert.doesNotMatch(src, /confirm: 'Estornar e encerrar em 1 minuto'/);
  assert.match(src, /confirm: 'Estornar e encerrar após a confirmação'/);
});
