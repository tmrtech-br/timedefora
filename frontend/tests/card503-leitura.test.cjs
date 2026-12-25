const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const src = path.join(__dirname, '..', 'src');
const read = (file) => fs.readFileSync(path.join(src, file), 'utf8');

const ADMIN_CSS = ['app/admin.css', 'app/admin/menu.module.css', 'components/console-edit/console-edit.css',
  ...fs.readdirSync(path.join(src, 'components/admin')).filter((f) => f.endsWith('.css')).map((f) => `components/admin/${f}`)];
// classes do painel que ficam no globals.css
const ADMIN_GLOBALS = /^\s*\.(cal|mp-|review-|param|field-help)/;

test('A27: letras do painel têm no mínimo 12 px', () => {
  const small = [];
  for (const file of [...ADMIN_CSS, 'app/globals.css']) {
    let selector = '';
    for (const line of read(file).split(/\r?\n/)) {
      if (line.includes('{')) selector = line;
      if (file === 'app/globals.css' && !ADMIN_GLOBALS.test(selector)) continue;
      for (const [, value, unit] of line.matchAll(/font-size:\s*(\d*\.?\d+)(px|rem)/g)) {
        if (Number(value) * (unit === 'rem' ? 16 : 1) < 12) small.push(`${file}: ${line.trim().slice(0, 90)}`);
      }
    }
  }
  assert.deepEqual(small, []);
});

test('A21: só o item atual do menu do painel fica realçado', () => {
  assert.doesNotMatch(read('app/admin/AdminLayout.tsx'), /menu-highlight/);
});
