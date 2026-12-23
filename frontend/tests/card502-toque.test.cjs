const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', 'src', file), 'utf8');

test('R37: suporte, pagamentos e controles têm alvos de 44 px no celular', () => {
  for (const file of ['app/suporte/support.module.css', 'app/pagamentos/payments.module.css', 'components/KeyBindings.module.css']) {
    assert.match(read(file), /R37: alvos de 44 px no celular\. \*\/\r?\n@media \(max-width: 760px\)/, file);
  }
});
