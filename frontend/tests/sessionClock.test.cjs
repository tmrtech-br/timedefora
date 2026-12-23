const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const ts = require('typescript');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../src/lib/sessionClock.ts'), 'utf8');
const context = { exports: {} };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, context);
const { sessionSecondsLeft, sessionClockUrgency, sessionTimeWarning } = context.exports;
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
test('nível de urgência do relógio da sessão segue os limiares de 1 min e 30 s', () => {
  assert.equal(sessionClockUrgency(120, false), 'normal');
  assert.equal(sessionClockUrgency(61, false), 'normal');
  assert.equal(sessionClockUrgency(60, false), 'warn');
  assert.equal(sessionClockUrgency(31, false), 'warn');
  assert.equal(sessionClockUrgency(30, false), 'critical');
  assert.equal(sessionClockUrgency(1, false), 'critical');
  assert.equal(sessionClockUrgency(0, true), 'ended');
});
test('card 505: sem "Faltam menos de X minutos"; só o aviso do último minuto', () => {
  for (let left = 61; left <= 900; left++) assert.equal(sessionTimeWarning(left), '');
  assert.equal(sessionTimeWarning(60), 'Falta menos de 1 minuto.');
  assert.equal(sessionTimeWarning(31), 'Falta menos de 1 minuto.');
  assert.equal(sessionTimeWarning(30), '');
  assert.equal(sessionTimeWarning(15), '');
  assert.equal(sessionTimeWarning(0), '');
});
