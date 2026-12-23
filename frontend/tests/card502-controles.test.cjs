const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', 'src', file), 'utf8');
const kb = () => read('components/KeyBindings.tsx');

test('R5: aviso de que o mapeamento vale no computador', () => assert.match(kb(), /Vale para teclado e mouse no computador/));

test('R12: avisa antes de sair com mudança não salva', () => {
  assert.match(kb(), /addEventListener\('beforeunload'/);
  assert.match(kb(), /Sair sem salvar\?/);
});

test('R13: bloco "Salvo neste navegador" com confirmação', () => {
  assert.match(kb(), />Salvo neste navegador</);
  assert.match(kb(), /Guardado neste navegador\./);
});

test('R14: voltar ao padrão pede confirmação', () => assert.match(kb(), /title: 'Voltar ao padrão\?'/));

test('R28: instrução de captura em barra fixa', () => assert.match(kb(), /className=\{styles\.listenBar\}/));

test('R29: sem ponto decimal e com o jargão explicado', () => {
  assert.doesNotMatch(kb(), /deadzone\.toFixed/);
  assert.match(kb(), /LS é o analógico esquerdo/);
});

test('R29: nas linhas o nome não repete o título do grupo', () => assert.match(kb(), /shortLabel\(a\.label\)/));
