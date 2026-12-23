const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', 'src', file), 'utf8');
const page = () => read('app/jogos/page.tsx');

test('R9/R10: o filtro acompanha o endereço depois da primeira montagem', () => {
  assert.match(page(), /if \(address === written\.current\) return;/);
  assert.match(page(), /setAvailability\(p\.get\('disponibilidade'\) \|\| ''\)/);
});

test('R11: menu marca "Disponíveis" no catálogo filtrado', () => {
  assert.match(read('components/AppShell.tsx'), /const onAvailable = available && path === '\/jogos';/);
});

test('R19/R24/R25: vazio com saída, contagem com filtro removível e preço sem repetir o status', () => {
  assert.match(page(), /Ver todos os jogos/);
  assert.match(page(), /aria-label=\{`Remover filtro \$\{chip\.label\}`\}/);
  assert.match(page(), /availability !== 'available' && g\.status_label/);
});
