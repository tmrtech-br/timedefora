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

test('R34: título do jogo em até 2 linhas no celular', () => {
  assert.match(read('app/minhas-filas/queues.module.css'), /-webkit-line-clamp: 2/);
  assert.match(read('app/suporte/support.module.css'), /-webkit-line-clamp: 2/);
});

test('R35: horários com data e "Fechar" na linha do título', () => {
  assert.match(read('components/QueueList.tsx'), /timeWithDay\(q\.estimated_start_at\)/);
  assert.match(read('app/globals.css'), /\.modal-shell:has\(\.queue-list\) > \.spread \{ flex-wrap: nowrap/);
});

test('R23: a estimativa é a da própria reserva, mesmo com duas no console', () => {
  assert.match(page(), /item\.is_me && item\.position === reservation\.queue\.position/);
});
