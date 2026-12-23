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

test('E3/E5: erro e vendas pausadas ficam fixos na home', () => {
  const page = read('app/page.tsx');
  assert.doesNotMatch(page, /ErrorBox/);
  assert.match(page, /<Alert kind="error" inline>/);
  assert.match(page, /<Alert kind="warn" inline>Vendas temporariamente pausadas/);
  assert.match(page, /Ver catálogo</);
  assert.match(read('components/HeroCarousel.tsx'), /paused\s*\? <Link[^>]*aria-label=\{`Ver detalhes/);
});

test('C9: "Assistir ao vivo" só aparece com transmissão no ar', () => {
  assert.match(read('components/HeroCarousel.tsx'), /const live = streams && [^;]*public_stream\?\.status === 'live'/);
  assert.match(read('components/HeroCarousel.tsx'), /\{live && <Link/);
  assert.match(read('app/jogos/[slug]/page.tsx'), /public_stream\?\.status === 'live' && <PublicStreamCard/);
});
