const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', 'src', file), 'utf8');

test('D1: jogo sem nenhuma avaliação mostra "Novo"', () => {
  for (const file of ['components/GameCard.tsx', 'app/jogos/[slug]/page.tsx']) {
    assert.match(read(file), /rating_count === 0/, file);
    assert.match(read(file), />Novo</, file);
  }
});
