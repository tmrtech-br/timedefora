const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const src = fs.readFileSync(path.join(__dirname, '..', 'src/components/admin/OwnerPayouts.tsx'), 'utf8');

test('Card 482: liberação parcial não é anunciada como liberada', () => {
  assert.match(src, /result\?\.settlement\?\.status === 'held'/);
  assert.match(src, /continua retida por outro motivo/);
});
