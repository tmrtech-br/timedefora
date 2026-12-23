const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '../src/app', file), 'utf8');

test('S5: as cores têm uma única fonte, o :root de globals.css', () => {
  for (const file of ['design.css', 'admin.css', 'public.css', 'motion.css']) assert.doesNotMatch(read(file), /^:root/m, file);
  const root = read('globals.css').match(/^:root\s*\{([^}]*)\}/m)[1];
  for (const [name, value] of [['--bg', '#101015'], ['--purple', '#c7b2ff'], ['--purple2', '#7045c2'], ['--header-h', '64px']]) {
    assert.equal(root.match(new RegExp(`${name}:`, 'g')).length, 1, name);
    assert.match(root, new RegExp(`${name}: ${value};`));
  }
});
