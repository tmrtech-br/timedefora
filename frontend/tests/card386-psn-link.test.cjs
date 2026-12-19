const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load(file) {
  const context = { exports: {}, require: () => ({}) };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText, context);
  return context.exports;
}
const { getLinkSteps, firstOpenStep, isLinkComplete, isExpiredLogin } = load('lib/psnLinkSteps.ts');
const { profileBlockReason } = load('components/owner/step2.ts');
const keys = (steps) => Array.from(steps, (s) => `${s.key}:${s.status}`);
const read = (f) => fs.readFileSync(path.join(__dirname, '../src', f), 'utf8');

test('sem login Sony: só a etapa Conta Sony está aberta e as demais ficam bloqueadas', () => {
  const steps = getLinkSteps({ status: 'pending' }, true);
  assert.deepEqual(keys(steps), ['sony:current', 'app:locked', 'query:locked']);
  assert.equal(firstOpenStep(steps), 'sony');
});

test('login feito mas sem teste NÃO libera o PlayStation App (vínculo Sony só vale após o teste)', () => {
  const steps = getLinkSteps({ status: 'linked', sony_tested: false }, true);
  assert.deepEqual(keys(steps), ['sony:current', 'app:locked', 'query:locked']);
  assert.equal(steps[0].stateLabel, 'Falta testar');
});

test('Sony testada libera o App; consulta PS5 só depois do App', () => {
  const steps = getLinkSteps({ status: 'linked', sony_tested: true }, true);
  assert.deepEqual(keys(steps), ['sony:done', 'app:current', 'query:locked']);
  const withApp = getLinkSteps({ status: 'linked', sony_tested: true, app_link_status: 'active' }, true);
  assert.deepEqual(keys(withApp), ['sony:done', 'app:done', 'query:current']);
  assert.equal(isLinkComplete(withApp), false);
});

test('vínculo completo exige consulta PS5 bem-sucedida; limpeza pendente do App reabre a etapa', () => {
  const full = { status: 'linked', sony_tested: true, app_link_status: 'active', ps5_queried: true };
  assert.equal(isLinkComplete(getLinkSteps(full, true)), true);
  assert.equal(firstOpenStep(getLinkSteps(full, true)), null);
  const cleanup = getLinkSteps({ ...full, app_link_cleanup_pending: true }, true);
  assert.deepEqual(keys(cleanup), ['sony:done', 'app:warn', 'query:locked']);
  assert.equal(isLinkComplete(cleanup), false);
});

test('App ativo com Sony expirada continua acessível para desvincular (#333)', () => {
  const steps = getLinkSteps({ status: 'expired', sony_tested: false, app_link_status: 'active' }, true);
  assert.deepEqual(keys(steps), ['sony:current', 'app:done', 'query:locked']);
});

test('consulta do PS5 registrada sem Sony testada não conta', () => {
  assert.equal(isLinkComplete(getLinkSteps({ status: 'linked', sony_tested: false, ps5_queried: true }, false)), false);
});

test('recurso do App desligado: duas etapas; PS4: só a Conta Sony', () => {
  assert.deepEqual(keys(getLinkSteps({ status: 'linked', sony_tested: true }, false)), ['sony:done', 'query:current']);
  assert.deepEqual(keys(getLinkSteps({ status: 'linked', sony_tested: true }, false, false)), ['sony:done']);
  assert.equal(isLinkComplete(getLinkSteps({ status: 'linked', sony_tested: true }, false, false)), true);
});

test('URL de retorno expirada ou já usada pede novo login', () => {
  assert.equal(isExpiredLogin('login_expired', ''), true);
  assert.equal(isExpiredLogin('psn_token_expired', ''), true);
  assert.equal(isExpiredLogin('x', 'invalid_grant'), true);
  assert.equal(isExpiredLogin('psn_login_failed', 'URL inválida'), false);
});

test('perfil do console só libera após Sony testada e PlayStation App', () => {
  assert.match(profileBlockReason(null, true), /login Sony/);
  assert.match(profileBlockReason({ sony_tested: false }, true), /login Sony/);
  assert.match(profileBlockReason({ sony_tested: true, psapp_linked: false }, true), /PlayStation App/);
  assert.equal(profileBlockReason({ sony_tested: true, psapp_linked: false }, false), '');
  assert.equal(profileBlockReason({ sony_tested: true, psapp_linked: true }, true), '');
});

test('admin e proprietário usam o mesmo assistente; o proprietário não usa mais o Testar solto', () => {
  assert.match(read('components/admin/PsnAccounts.tsx'), /<PsnLinkWizard scope="admin"/);
  assert.match(read('components/owner/OwnerPsn.tsx'), /<PsnLinkWizard scope="owner"/);
  assert.doesNotMatch(read('components/owner/OwnerPsn.tsx'), />Testar</);
  assert.match(read('components/owner/OwnerRegistration.tsx'), /<OwnerConsoleProfile[\s\S]*validateButton/);
});

test('o assistente não usa QR code nem guarda a URL de retorno em armazenamento do navegador', () => {
  const wizard = read('components/PsnLinkWizard.tsx');
  assert.doesNotMatch(wizard, /qrcode|QRCode|localStorage|sessionStorage/i);
});
