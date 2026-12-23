const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', 'src', file), 'utf8');

test('E1: falha passageira não apaga sala de espera nem pagamento', () => {
  for (const file of ['app/sessoes/[id]/page.tsx', 'app/checkout/[id]/page.tsx']) {
    assert.match(read(file), /if \(error && !r\) return/, file);
    assert.match(read(file), /Reconectando/, file);
  }
});
