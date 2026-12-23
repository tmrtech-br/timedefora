const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', 'src', file), 'utf8');
const page = () => read('app/pagamentos/page.tsx');

test('R32: cartões no tablet', () => assert.match(read('app/pagamentos/payments.module.css'), /min-width: 701px\) and \(max-width: 1100px/));

test('R17: erro fixo no lugar da lista', () => {
  assert.match(page(), /<BlockError what="os pagamentos"/);
  assert.doesNotMatch(page(), /ErrorBox/);
});

test('R20: vazio com próxima ação', () => {
  assert.match(page(), /href="\/jogos">Ver jogos/);
  assert.match(page(), /<p>Nenhum pagamento encontrado para esses filtros\.<\/p>/);
});

test('R31: filtros aplicam ao mudar, sem botão Filtrar', () => {
  assert.doesNotMatch(page(), />Filtrar</);
  assert.match(page(), /setTimeout\(\(\) => setSearch\(filters\.q\), 300\)/);
});

test('R6: selo "simulado" só com pagamentos reais desligados', () => assert.match(page(), /payment\.provider === 'simulated' && testMode &&/));
