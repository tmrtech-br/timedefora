const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const read = name => fs.readFileSync(path.join(__dirname, '../src/components', name), 'utf8');
const source = read('NativeConnection.tsx');

async function consult(failure) {
  const calls = [], errors = [];
  class ApiError extends Error {}
  const context = { generation: { current: 0 }, consoleId: 'console', scope: 'admin',
    value: { agent_id: 'draft-agent' }, accountId: 'account', context: 'draft',
    onSelect() {}, setResult() {}, setLoading() {}, setErrorCode() {}, setError: e => errors.push(e),
    ApiError, safeErrorMessage: e => e.message,
    post: async (url, body) => { calls.push({ url, body }); if (failure) throw new ApiError(failure); return { options: [] }; } };
  const code = source.slice(source.indexOf('async function discover()'), source.indexOf('  return <fieldset'))
    .replace('post<{ options: Option[] }>', 'post');
  vm.runInNewContext(code, context);
  await context.discover();
  return { calls, errors };
}

test('consulta envia agente do formulário antes do primeiro salvamento', async () => {
  const { calls } = await consult();
  assert.equal(calls[0].body.agent_id, 'draft-agent');
  assert.equal(calls[0].body.account_id, 'account');
});
test('consulta mostra motivo sanitizado fornecido pela API', async () => {
  const { errors } = await consult('O agente autorizado não está disponível.');
  assert.equal(errors.at(-1), 'O agente autorizado não está disponível.');
});
test('somente admin permite salvar configuração parcial PS5', () => {
  assert.equal(/disabled=\{[^}]*needsOption && !optionId && !savedSelection/.test(read('admin/Consoles.tsx')), false);
  assert.equal(/disabled=\{[^}]*needsOption && !optionId && !savedSelection/.test(read('owner/OwnerConnection.tsx')), true);
});
