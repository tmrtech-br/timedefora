const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const ts = require('typescript');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../src/lib/sessionClock.ts'), 'utf8');
const context = { exports: {} };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, context);
const { sessionSecondsLeft } = context.exports;
const end = '2026-12-02T12:30:00Z';
const now = Date.parse('2026-12-02T12:00:00Z');

test('encerrada zera mesmo com contrato futuro e passagem do tempo', () => {
  assert.equal(sessionSecondsLeft('ended', end, now), 0);
  assert.equal(sessionSecondsLeft('ended', end, now + 5000), 0);
});
test('pronta e ativa contam e nunca ficam negativas', () => {
  for (const status of ['ready', 'active']) {
    assert.equal(sessionSecondsLeft(status, end, now), 1800);
    assert.equal(sessionSecondsLeft(status, end, now + 5000), 1795);
    assert.equal(sessionSecondsLeft(status, end, now + 3600000), 0);
  }
});
test('reconexão preserva saldo no instante da queda', () => {
  const downAt = now + 10000;
  assert.equal(sessionSecondsLeft('active', end, downAt), 1790);
  assert.equal(sessionSecondsLeft('ended', end, downAt), 0);
});
test('perfil sem confirmação congela o saldo durante toda a espera', () => {
  const since = '2026-12-02T12:10:00Z';
  assert.equal(sessionSecondsLeft('active', end, now + 1200000, since), 1200);
  assert.equal(sessionSecondsLeft('ended', end, now + 1200000, since), 0);
  assert.equal(sessionSecondsLeft('active', end, now + 1200000, 'invalid'), 600);
});
