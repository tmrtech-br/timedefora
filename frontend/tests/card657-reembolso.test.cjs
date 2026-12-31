// Card 657: valores do cancelamento e linhas de dinheiro do comprovante.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const source = fs.readFileSync(path.join(__dirname, '../src/lib/refunds.ts'), 'utf8');
const context = { exports: {} };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, context);
const { cancelAmounts, receiptParts } = context.exports;
const plain = (value) => JSON.parse(JSON.stringify(value));

const quote = (automatic, refund_cents, retained_cents, band) => ({ refund_quote: { band, automatic, refund_cents, retained_cents, message: '' } });
const receipt = (extra) => ({ kind: 'cancellation', amount_cents: 2000, paid_cents: 5000,
  earlier_cents: 0, used_cents: 0, retained_cents: 0, unrefunded_cents: 0, ...extra });
const keys = (r) => plain(receiptParts(r)).map((part) => part.key);
const total = (r) => plain(receiptParts(r)).filter((part) => part.key !== 'paid').reduce((sum, part) => sum + part.cents, 0);

test('os três quadros usam a cotação do servidor', () => {
  assert.deepEqual(plain(cancelAmounts(quote(true, 1000, 1000, 'late'))), { paid: 2000, back: 1000, kept: 1000 });
});

test('na análise da equipe não há quadro: nada é mostrado como retido', () => {
  assert.equal(cancelAmounts(quote(false, 0, 0, 'manual')), null);
  assert.equal(cancelAmounts(quote(false, 0, 0, 'review')), null);
  assert.equal(cancelAmounts({}), null);
});

test('comprovante com dois estornos fecha com o valor pago', () => {
  const r = receipt({ earlier_cents: 1000, retained_cents: 2000 });
  assert.deepEqual(keys(r), ['back', 'paid', 'earlier', 'kept']);
  assert.equal(total(r), r.paid_cents);
});

test('tempo jogado não aparece como valor retido', () => {
  const r = receipt({ amount_cents: 2500, used_cents: 2500 });
  assert.deepEqual(keys(r), ['back', 'paid', 'used']);
  assert.equal(total(r), r.paid_cents);
});

test('devolução integral mostra retido zero e sobra sem cancelamento tem rótulo próprio', () => {
  assert.deepEqual(keys(receipt({ amount_cents: 5000 })), ['back', 'paid', 'kept']);
  assert.deepEqual(keys(receipt({ kind: 'other', unrefunded_cents: 3000 })), ['back', 'paid', 'unrefunded']);
});
