const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (p) => fs.readFileSync(path.join(__dirname, '..', p), 'utf8');

test('a tela do streamer não mostra o aviso de versão futura dos termos', () => {
  const page = read('src/app/streamer/page.tsx');
  assert.doesNotMatch(page, /UpcomingTerms|upcoming_terms|Ler a nova versão/);
  assert.doesNotMatch(read('src/app/public.css'), /\.terms-upcoming/);
});

test('termos de streamer e proprietário usam a mesma largura de leitura', () => {
  const css = read('src/app/public.css');
  const width = (selector) => css.match(new RegExp(`^\\${selector} \\{[^}]*?max-width: (\\d+)px`, 'm'))?.[1];
  assert.ok(width('.streamer-terms'));
  assert.equal(width('.enroll'), width('.streamer-terms'));
});
