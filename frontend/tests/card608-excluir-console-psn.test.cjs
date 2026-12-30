const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const context = { exports: {}, Error };
vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/lib/psnRemoval.ts'), 'utf8'),
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText, context);
const { consolePsnAccounts, unusedPsnAccounts, deleteConsoleThenAccounts, withUnlinkHint } = context.exports;

const account = { id: 'a1', label: 'Teste' };
const one = { id: 'c1', name: 'PS5 A', psn_account_id: 'a1' };

test('conta só deste console é oferecida; compartilhada (em uso ou pedida) informa quem usa', () => {
  assert.equal(consolePsnAccounts(one, [one], [account])[0].sharedWith.length, 0);
  const other = { id: 'c2', name: 'PS5 B', psn_account_id: null, owner_requested_psn_account_id: 'a1' };
  assert.deepEqual([...consolePsnAccounts(one, [one, other], [account])[0].sharedWith], ['PS5 B']);
});

test('atalho só para conta sem console e com as listas carregadas', () => {
  assert.equal(unusedPsnAccounts([one], [account]).length, 0);
  assert.equal(unusedPsnAccounts([], [account]).length, 1);
  assert.equal(unusedPsnAccounts(null, [account]).length, 0);
});

test('conta B do multiplayer não ganha atalho, com ou sem console', () => {
  const guest = { id: 'b1', label: 'Conta B', multiplayer_guest: true };
  assert.deepEqual([...unusedPsnAccounts([one], [account, guest])], []);
  assert.deepEqual([...unusedPsnAccounts([], [guest])], []);
});

test('exclui o console antes da conta', async () => {
  const calls = [];
  await deleteConsoleThenAccounts(async () => calls.push('console'), async (a) => calls.push(a.id), [account]);
  assert.deepEqual(calls, ['console', 'a1']);
});

test('console recusado não apaga a conta', async () => {
  let removed = 0;
  await assert.rejects(deleteConsoleThenAccounts(async () => { throw new Error('Há reservas futuras.'); }, async () => removed++, [account]), /reservas futuras/);
  assert.equal(removed, 0);
});

test('falha só na conta diz que o console já foi excluído', async () => {
  await assert.rejects(deleteConsoleThenAccounts(async () => {}, async () => { throw new Error('Agente fora do ar.'); }, [account]),
    /console foi excluído, mas a conta PSN não: Teste \(Agente fora do ar\.\)/);
});

test('conta em uso diz onde clicar; outros erros passam intactos', async () => {
  const inUse = Object.assign(new Error('Desvincule a conta PSN.'), { code: 'account_in_use' });
  await assert.rejects(withUnlinkHint(async () => { throw inUse; }, 'owner'),
    (e) => /exclua primeiro cada console citado/.test(e.message) && !/outra conta|Editar/.test(e.message));
  await assert.rejects(withUnlinkHint(async () => { throw inUse; }, 'admin'), /Desvincular conta PSN/);
  const other = new Error('outro');
  await assert.rejects(withUnlinkHint(async () => { throw other; }, 'owner'), (e) => e === other);
});
