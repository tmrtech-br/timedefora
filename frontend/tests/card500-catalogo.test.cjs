const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', 'src', file), 'utf8');
const page = () => read('app/jogos/page.tsx');

test('D2: catálogo sem filtro de preço máximo', () => {
  assert.doesNotMatch(page(), /max_price_cents|Qualquer preço|Até R\$/);
});

test('S2: filtro de console vem das plataformas ativas', () => {
  assert.doesNotMatch(page(), /<option value="xbox">|<option value="nintendo">/);
  assert.match(page(), /filters\?\.platforms\.map\(\(p\) => p\.family\)/);
});

test('L3: filtros num painel no celular, com Limpar', () => {
  assert.match(page(), /className="btn filters-toggle" aria-expanded=\{panel\}/);
  assert.match(page(), />Limpar<\/button>/);
  assert.match(read('app/design.css'), /\.catalog-filters:not\(\.open\) \.field:not\(\.catalog-search\) \{ display: none; \}/);
});

test('E6: catálogo com erro mostra aviso em linha', () => {
  assert.doesNotMatch(page(), /ErrorBox/);
  assert.match(page(), /<Alert kind=\{data \? 'warn' : 'error'\} inline>/);
});

test('C6: preço do catálogo por minuto', () => {
  assert.doesNotMatch(page(), /a partir de/);
  assert.match(page(), /perMinute\(g\.price_per_minute_cents\)\}\/min/);
});
