const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

test('agenda: fim de janela em console de proprietário fica desabilitado e explicado', () => {
  const src = fs.readFileSync(path.join(__dirname, '../src/components/admin/Agenda.tsx'), 'utf8');
  assert.match(src, /disabled: r\.owner_console/);
  assert.match(src, /definido pelo proprietário/);
});
