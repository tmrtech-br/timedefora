const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const src = fs.readFileSync(path.join(__dirname, '..', 'src/components/admin/Params.tsx'), 'utf8');

test('Card 597: provedor de pagamento é uma escolha única (nunca dois ativos), só superadmin', () => {
  assert.match(src, /Pagamentos e recebimentos/);
  assert.match(src, /type="radio"[^>]*name="payment_gateway"/);
  assert.match(src, /\['mercadopago', 'Mercado Pago'\]/);
  assert.match(src, /\['stripe', 'Stripe \(somente teste\)'\]/);
  assert.match(src, /ask\('payment_gateway', id,/);
  assert.match(src, /key === 'payment_gateway'[^\n]*&& !isSuper\) return;/);
});
