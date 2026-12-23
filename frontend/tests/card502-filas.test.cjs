const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', 'src', file), 'utf8');
const page = () => read('app/minhas-filas/page.tsx');

test('R16: erro fixo no lugar do esqueleto', () => {
  assert.match(page(), /<BlockError what="as suas filas"/);
  assert.match(page(), /!data \? !error && <Skeleton/);
});

test('R22: quem está jogando vê "Voltar ao jogo"', () => assert.match(page(), /status === 'playing' \? 'Voltar ao jogo' : 'Sala de espera'/));

test('R23: estimativa de horário no cartão', () => assert.match(page(), /Sua vez por volta de/));
