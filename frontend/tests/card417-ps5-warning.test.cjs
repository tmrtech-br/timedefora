const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const source = fs.readFileSync(require('node:path').join(__dirname, '../src/components/admin/Consoles.tsx'), 'utf8');
const start = source.indexOf('export function needsPs5SelectionWarning(');
const end = source.indexOf('\n}', start) + 2;
assert.ok(start >= 0 && end > start);
const code = ts.transpileModule(source.slice(start, end), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
const context = { exports: {} }; vm.runInNewContext(code, context);
const warning = context.exports.needsPs5SelectionWarning;
const saved = { agent_id: 'agent', psn_account_id: 'account', network_route: 'internet_psn' };
for (const field of ['agent_id', 'psn_account_id']) {
  test(`avisa alteração de ${field} sem seleção`, () => {
    assert.equal(warning('PS5', saved, { ...saved, [field]: 'other' }, false), true);
    assert.equal(warning('PS5', saved, { ...saved, [field]: 'other' }, true), false);
    assert.equal(warning('PS4', saved, { ...saved, [field]: 'other' }, false), false);
  });
}
test('mudança de LAN para PSN avisa quando não há seleção', () => {
  assert.equal(warning('PS5', { ...saved, network_route: 'lan' }, saved, false), true);
});
test('sem mudança não exige seleção', () => assert.equal(warning('PS5', saved, saved, false), false));

test('PS5 em LAN não pede seleção ao alterar agente', () => {
  const lan = { ...saved, network_route: 'lan' };
  assert.equal(warning('PS5', lan, { ...lan, agent_id: 'outro' }, false), false);
});
test('mudança para LAN não pede uma seleção que a rota não oferece', () => {
  assert.equal(warning('PS5', saved, { ...saved, network_route: 'lan' }, false), false);
});
