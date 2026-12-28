const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const src = (rel) => fs.readFileSync(path.join(__dirname, '..', 'src', rel), 'utf8');

test('Card 582: Params.tsx expõe toggle checkout_connection_consent_enabled restrito a superadmin sem expor policy_documents', () => {
  const params = src('components/admin/Params.tsx');
  assert.match(params, /key:\s*'checkout_connection_consent_enabled'/);
  assert.match(params, /checkout_connection_consent_enabled[\s\S]*superadmin/i);
  assert.match(params, /checkout_connection_consent_enabled'[\s\S]*!isSuper/);
  assert.doesNotMatch(params, /\bpolicy_documents\b/);
});

test('Card 582: checkout e reserva não criam bloco extra de resumo (aviso somente dentro do termo)', () => {
  const checkout = src('app/checkout/[id]/page.tsx');
  const booking = src('app/jogos/[slug]/page.tsx');

  assert.doesNotMatch(checkout, /Importante antes de pagar/i);
  assert.doesNotMatch(checkout, /não ficam salvos/i);
  assert.doesNotMatch(checkout, /conta PSN do proprietário/i);

  assert.doesNotMatch(booking, /Aviso da sessão/i);
  assert.doesNotMatch(booking, /não ficam salvos/i);
  assert.doesNotMatch(booking, /conta PSN do proprietário/i);
});

test('Card 582: ConnectionTerms e links de aceite fora da frase garantem alvo >= 44 px sem ::after nem sobreposição', () => {
  const css = src('app/checkout/[id]/checkout.module.css');
  assert.match(css, /\.termsClose\s*\{[^}]*min-height:\s*44px/);
  assert.match(css, /\.acceptLinks\s*\{[^}]*gap:/);
  assert.match(css, /\.acceptLinks\s+a[\s\S]*min-height:\s*44px/);
  assert.match(css, /\.inlineLink\s*\{[^}]*min-height:\s*44px/);
  assert.doesNotMatch(css, /::after/);
});
