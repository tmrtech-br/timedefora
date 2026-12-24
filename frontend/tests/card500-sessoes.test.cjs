const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (file) => fs.readFileSync(path.join(__dirname, '..', 'src', file), 'utf8');

test('E1: falha passageira não apaga sala de espera nem pagamento', () => {
  for (const file of ['app/sessoes/[id]/page.tsx', 'app/checkout/[id]/page.tsx']) {
    assert.match(read(file), /if \(error && !r\) return/, file);
    assert.match(read(file), /Reconectando/, file);
  }
});

test('C4: Pagar e Sala de espera visíveis', () => {
  const page = read('app/sessoes/page.tsx');
  assert.match(page, /<Link className="btn primary" href=\{`\/checkout\/\$\{r\.id\}`\}>Pagar<\/Link>/);
  assert.match(page, />Sala de espera<\/Link>/);
});

test('L6: próximas em destaque, jogo como título', () => {
  const page = read('app/sessoes/page.tsx');
  assert.match(page, />Próximas<\/h2>/);
  assert.match(page, /<th>Jogo<\/th><th>Período<\/th>/);
});

test('L1 e L8: total e botão no topo do celular, capa em miniatura', () => {
  const css = read('app/checkout/[id]/checkout.module.css');
  assert.match(css, /\.col \{ display: contents; \}/);
  assert.match(css, /\.payCard \{ order: 1; \}/);
  assert.match(css, /\.cover \{ width: 84px; height: 112px;/);
});

test('L5: sala de espera recolhe teste, conexão e cancelamento', () => {
  const page = read('app/sessoes/[id]/page.tsx');
  assert.equal((page.match(/<Collapsible /g) || []).length, 2);
  assert.match(page, /<summary>Cancelar reserva ou pedir arrependimento \(CDC\)<\/summary>/);
});
