const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', 'src', file), 'utf8');
const page = () => read('app/jogos/[slug]/page.tsx');

test('C3: visitante tem o botão habilitado e vai para o cadastro', () => {
  assert.match(page(), /disabled=\{Boolean\(me\) && \(busy \|\|/);
  assert.match(page(), /if \(!me\) return router\.push\(`\/cadastrar\?proximo=/);
});

test('C8: um modo padrão e só os campos dele', () => {
  assert.match(page(), /const mode = [^;]*queueEnabled \? 'queue' : scheduledEnabled \? 'scheduled' : null;/);
  assert.match(page(), /\{mode === 'queue' && <fieldset/);
  assert.match(page(), /\{mode === 'scheduled' && <fieldset/);
});

test('E2: falha passageira não apaga a página do jogo', () => {
  assert.match(page(), /if \(error && !g\) return/);
  assert.match(page(), /Reconectando/);
});

// Protótipo do dono (23/12): no celular a ordem passou a ser capa, disponibilidade, reserva e "quando libera".
test('L4: descrição recolhida e disponibilidade antes da reserva no celular', () => {
  assert.match(page(), /Ler mais/);
  const css = read('app/jogos/[slug]/game-detail.module.css');
  assert.match(css, /\.clamped\s*\{[^}]*max-height:\s*4\.65em[^}]*overflow:\s*hidden/);
  assert.doesNotMatch(css, /game-availability[^}]*order:/);
});

test('T4: textos para o jogador', () => {
  for (const file of ['app/jogos/[slug]/page.tsx', 'app/jogos/page.tsx', 'app/como-funciona/page.tsx']) {
    assert.doesNotMatch(read(file), /pelo servidor|America\/Fortaleza'|\(\{quote\.timezone/, file);
  }
  assert.match(page(), /!m\.startsWith\('Restam '\)/);
});
