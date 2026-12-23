const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', 'src', file), 'utf8');
const page = () => read('app/suporte/page.tsx');
const talk = () => read('app/suporte/TicketConversation.tsx');

test('R8: dados técnicos só para a equipe', () => assert.match(talk(), /\{\(audit \|\| isStaff\(me\)\) && data\.technical_context && \(/));

test('R18: erro dentro de "Meus chamados"', () => {
  assert.match(page(), /<BlockError what="os seus chamados"/);
  assert.doesNotMatch(page(), /ErrorBox/);
});

test('R21: o botão desabilitado explica o mínimo', () => assert.match(page(), /pelo menos 3 caracteres/));

test('R26: "Remover da lista" no lugar de "Excluir"', () => {
  for (const source of [page(), talk()]) {
    assert.doesNotMatch(source, /Excluir/);
    assert.match(source, /Remover da lista/);
  }
});

test('R27: remover fica no topo, longe de Enviar', () => assert.match(talk(), /className=\{styles\.conversationTop\}/));
