const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');

test('P3: banner do IGDB oferece 720p para telas pequenas e prioriza o atual', () => {
  const src = read('components/HeroCarousel.tsx');
  assert.match(src, /\/t_720p\/'\)\} 1280w/);
  assert.equal(src.match(/fetchPriority=\{i === index \? 'high' : 'low'\}/g).length, 2);
});

test('P3: capas dos cartões são adiadas', () => {
  assert.match(read('components/GameCard.tsx'), /className="game-art-img"[^>]*loading="lazy"/);
});

test('P1: título e texto fixos aparecem antes dos dados e da checagem de manutenção', () => {
  assert.match(read('components/HomeLoading.tsx'), /<h1[^>]*>[\s\S]*Sua locadora de games na nuvem\./);
  assert.match(read('app/page.tsx'), /<HomeLoading \/>/);
  assert.match(read('components/MaintenanceGate.tsx'), /pathname === '\/'\) return [\s\S]*?<aside className="sidebar"[\s\S]*?<HomeLoading/);
});
