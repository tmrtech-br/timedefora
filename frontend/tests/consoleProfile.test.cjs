const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const context = { exports: {} };
vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/lib/consoleProfile.ts'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
}).outputText, context);
const { normalizeProfileName, profileNameError, rejectionReasonError } = context.exports;

test('recusa exige 10 a 1000 pontos Unicode após strip, sem controles inválidos', () => {
  for (const value of ['', '   ', 'curto', 'x'.repeat(1001), 'Nome\x00invalido']) assert.ok(rejectionReasonError(value));
  for (const value of ['  ' + 'x'.repeat(10) + '  ', '😀'.repeat(1000), 'Corrija o nome.\nConfira a barra.']) assert.equal(rejectionReasonError(value), undefined);
});

test('rejeita nomes vazios e apenas espaços conforme strip da API', () => {
  for (const value of ['', ' ', '\t\n', '\u0085', '\u001c\u001f', '\u3000']) assert.equal(profileNameError(value), 'Preencha este campo.');
});

test('limite considera 80 pontos Unicode depois da normalização', () => {
  for (const ch of ['A', 'á', '😀']) {
    assert.equal(profileNameError(` ${ch.repeat(80)} `), undefined);
    assert.equal(profileNameError(ch.repeat(81)), 'Use até 80 caracteres.');
  }
});

test('rejeita controles internos menores que 32, como a API', () => {
  for (let n = 0; n < 32; n++) assert.equal(profileNameError(`Nome${String.fromCharCode(n)}Teste`), 'Não use caracteres de controle.');
});

test('preserva texto exato e diferenças entre strip Python e trim JavaScript', () => {
  assert.equal(normalizeProfileName('\u0085 Nome  do Console \u001c'), 'Nome  do Console');
  assert.equal(normalizeProfileName('\ufeffNome\ufeff'), '\ufeffNome\ufeff');
  assert.equal(profileNameError('Nome\u007fTeste'), undefined);
});
