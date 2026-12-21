const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const readSrc = (rel) => fs.readFileSync(path.join(__dirname, '..', 'src', rel), 'utf8');

test('Card 477: PaymentAccountSection protege segredos, exige superadmin+2FA e nunca loga credenciais', () => {
  const src = readSrc('components/admin/PaymentAccountSection.tsx');
  const params = readSrc('components/admin/Params.tsx');

  // Integrado em Parâmetros dentro da seção retrátil
  assert.match(params, /import PaymentAccountSection/);
  assert.match(params, /<PaymentAccountSection/);

  // Campos de segredo são somente escrita (password + new-password)
  const passwordMatches = src.match(/type="password"/g) || [];
  const autoCompleteMatches = src.match(/autoComplete="new-password"/g) || [];
  assert.equal(passwordMatches.length, 2, 'Access Token e Webhook Secret devem usar type="password"');
  assert.equal(autoCompleteMatches.length, 2, 'Access Token e Webhook Secret devem usar autoComplete="new-password"');

  // Nunca grava segredos em console ou storage
  assert.doesNotMatch(src, /console\.(log|info|warn|error|debug)/);
  assert.doesNotMatch(src, /localStorage|sessionStorage/);

  // Restrição de edição: superadmin + permissão level:superadmin + MFA confirmado
  assert.match(src, /me\?\.roles\.includes\('superadmin'\)/);
  assert.match(src, /level:superadmin/);
  assert.match(src, /me\?\.mfa_enabled && me\?\.mfa_verified/);

  // Confirmação em 2 etapas, motivo >= 5 chars, bloqueio de segredo no motivo e PUT no endpoint correto
  assert.match(src, /cleanReason\.length < 5/);
  assert.match(src, /cleanReason\.includes\(token\)/);
  assert.match(src, /put\('\/admin\/settings\/payment-account'/);

  // Limpeza de estado em memória ao desmontar
  assert.match(src, /setAccessToken\(''\)/);
  assert.match(src, /setWebhookSecret\(''\)/);
  assert.match(src, /setTotpCode\(''\)/);
});
