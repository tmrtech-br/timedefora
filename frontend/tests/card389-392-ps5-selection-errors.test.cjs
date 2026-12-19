const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (...p) => fs.readFileSync(path.join(__dirname, '..', 'src', ...p), 'utf8');
const lib = read('lib', 'ps5SelectionErrors.ts');
const owner = read('components', 'owner', 'OwnerConnection.tsx');

test('cada código de aparelho em uso orienta a falar com o suporte', () => {
  for (const code of ['ps5_device_platform_owned', 'ps5_device_other_owner', 'ps5_device_other_holder',
    'ps5_device_alias_conflict', 'ps5_device_identity_mismatch']) {
    const m = lib.match(new RegExp(`${code}: '([^']+)'`));
    assert.ok(m, code);
    assert.match(m[1], /suporte/i);
  }
});
test('códigos de conta/agente/console não recebem dica de suporte genérica', () => {
  for (const code of ['ps5_account_mismatch', 'ps5_agent_mismatch', 'ps5_console_unavailable']) {
    assert.equal(lib.includes(code), false);
  }
});
test('tela Conexão e transmissão guarda o código da API e mostra a orientação', () => {
  assert.match(owner, /setDeviceCode\(String\(\(error as \{ code\?: unknown \}\)\?\.code/);
  assert.match(owner, /ps5DeviceSupportHint\(deviceCode\)/);
  assert.match(owner, /\{msg\}/, 'mensagem do backend continua visível');
});
