const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const src = fs.readFileSync(path.join(__dirname, '..', 'src/components/admin/PaymentAccountSection.tsx'), 'utf8');

test('Card 480: pendências da conta atual são listadas e exigem confirmação antes de salvar', () => {
  assert.match(src, /\/admin\/settings\/payment-account\/pendencies/);
  assert.match(src, /void loadPendencies\(\);/);
  assert.match(src, /Há pendências na conta atual do Mercado Pago/);
  assert.match(src, /pendencies\?\.items\.length && !pendingSeen/);
  assert.match(src, /confirm_pending: pendingSeen/);
  assert.match(src, /payment_pending_confirmation_required/);
});
