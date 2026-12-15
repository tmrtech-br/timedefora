const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function loadTs(relPath) {
  const full = path.join(__dirname, '..', relPath);
  const src = fs.readFileSync(full, 'utf8');
  const js = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const mod = { exports: {} };
  vm.runInNewContext(js, { module: mod, exports: mod.exports, require });
  return mod.exports;
}

const cloud = loadTs('src/lib/ps5Cloud.ts');

test('avisos em português claro para ausência de vínculo Cloud (admin e proprietário)', () => {
  const adminMissing = cloud.cloudBindingNotice(
    { status: 'missing', display_name: null, confirmed_at: null, approved_at: null, revision: null, psapp_ready: true },
    { scope: 'admin', psappLinkEnabled: false },
  );
  assert.equal(adminMissing.kind, 'warn');
  assert.match(adminMissing.text, /ainda não possui vínculo Cloud/);
  assert.doesNotMatch(adminMissing.text, /publicação do PS5 fica bloqueada/);

  const adminBlocked = cloud.cloudBindingNotice(
    { status: 'missing', display_name: null, confirmed_at: null, approved_at: null, revision: null, psapp_ready: true },
    { scope: 'admin', psappLinkEnabled: true },
  );
  assert.equal(adminBlocked.kind, 'warn');
  assert.match(adminBlocked.text, /publicação do PS5 fica bloqueada/);

  const ownerNoAgent = cloud.cloudBindingNotice(
    { status: 'psapp_required', display_name: null, confirmed_at: null, approved_at: null, revision: null, psapp_ready: false },
    { scope: 'owner', hasAgent: false },
  );
  assert.equal(ownerNoAgent.kind, 'info');
  assert.match(ownerNoAgent.text, /vincular o agente na aprovação/);

  const ownerProposed = cloud.cloudBindingNotice(
    { status: 'proposed', display_name: 'PS5 Sala', confirmed_at: '2026-12-15', approved_at: null, revision: 1, psapp_ready: true },
    { scope: 'owner', hasAgent: true },
  );
  assert.equal(ownerProposed.kind, 'info');
  assert.match(ownerProposed.text, /PS5 Sala/);
  assert.match(ownerProposed.text, /Aguardando aprovação da equipe/);

  const active = cloud.cloudBindingNotice(
    { status: 'active', display_name: 'PS5 Sala', confirmed_at: '2026-12-15', approved_at: '2026-12-15', revision: 1, psapp_ready: true },
    { scope: 'admin', psappLinkEnabled: true },
  );
  assert.equal(active, null);
});

test('payload de confirmação nunca carrega DUID bruto e exige confirmação booleana explícita', () => {
  const payload = cloud.cloudBindingPayload({
    accountId: 'acc-1',
    optionId: 'opaque-aes-gcm-option',
    confirmed: true,
    agentId: 'agent-1',
  });
  assert.deepEqual({ ...payload }, {
    account_id: 'acc-1',
    option_id: 'opaque-aes-gcm-option',
    confirmed: true,
    agent_id: 'agent-1',
  });
  assert.equal('ps5_cloud_duid' in payload, false);
  assert.equal('duid' in payload, false);
  assert.equal(cloud.cloudBindingPayload({ accountId: 'a', optionId: 'o', confirmed: false }).confirmed, false);
});

test('R3: banner visível de aviso quando psapp_link_enabled=false e bloqueio quando true', () => {
  const missing = { status: 'missing', display_name: null, confirmed_at: null, approved_at: null, revision: null, psapp_ready: true };
  const warnFlagOff = cloud.cloudMissingBanner(missing, { scope: 'admin', psappLinkEnabled: false, method: 'remote_play_direct' });
  assert.ok(warnFlagOff);
  assert.match(warnFlagOff.title, /sem vínculo Cloud/i);
  assert.match(warnFlagOff.text, /abertura e a reabertura automática/i);

  const blockFlagOn = cloud.cloudMissingBanner(missing, { scope: 'admin', psappLinkEnabled: true, method: 'remote_play_direct' });
  assert.ok(blockFlagOn);
  assert.match(blockFlagOn.title, /Publicação bloqueada/i);

  assert.equal(cloud.cloudMissingBanner(missing, { scope: 'admin', psappLinkEnabled: false, method: 'simulated' }), null);
  assert.equal(
    cloud.cloudMissingBanner({ ...missing, status: 'active' }, { scope: 'admin', psappLinkEnabled: false, method: 'remote_play_direct' }),
    null,
  );
});
