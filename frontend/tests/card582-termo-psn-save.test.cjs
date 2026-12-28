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

test('Card 582: checkout tem ponto único do termo abaixo da política de cancelamento e sem texto de cancelamento inline', () => {
  const checkout = src('app/checkout/[id]/page.tsx');
  const openCalls = checkout.match(/setTermsOpen\(true\)/g) || [];
  assert.equal(openCalls.length, 1, 'termo deve ter exatamente um ponto de entrada no checkout');
  assert.doesNotMatch(checkout, /Cancelando com pelo menos/i);
  assert.doesNotMatch(checkout, /art\. 49 do CDC/i);
  assert.match(checkout, /r\.connection_policy \? 'dos documentos abaixo:' : 'da política abaixo:'/);
  assert.match(checkout, /href="\/politica-cancelamento"[^>]*>Política de cancelamento e reembolso<\/Link>[\s\S]*setTermsOpen\(true\)/);
  assert.match(checkout, /className=\{styles\.netActions\}[\s\S]*Abrir teste de conexão[\s\S]*<\/div>/);
  const netSection = checkout.match(/aria-labelledby="checkout-conexao"[\s\S]*?<\/section>/);
  assert.ok(netSection, 'secao Teste de conexao deve existir');
  assert.doesNotMatch(netSection[0], /setTermsOpen|connection_policy/);
});

test('Card 582: ConnectionTerms e links de aceite empilhados garantem alvo >= 44 px sem ::after nem sobreposição', () => {
  const css = src('app/checkout/[id]/checkout.module.css');
  assert.match(css, /\.termsClose\s*\{[^}]*min-height:\s*44px/);
  assert.match(css, /\.acceptLinks\s*\{[^}]*flex-direction:\s*column/);
  assert.match(css, /\.acceptLinks\s*\{[^}]*gap:/);
  assert.match(css, /\.acceptLinks\s+a[\s\S]*min-height:\s*44px/);
  assert.match(css, /\.inlineLink\s*\{[^}]*min-height:\s*44px/);
  assert.doesNotMatch(css, /::after/);
});
