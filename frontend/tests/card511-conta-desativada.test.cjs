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
const { getLinkSteps } = load('lib/psnLinkSteps.ts');

test('conta desativada: nenhuma etapa aparece como concluída', () => {
  const steps = getLinkSteps({ status: 'disabled', sony_tested: true, ps5_queried: true, app_link_status: 'active' }, true);
  assert.deepEqual(Array.from(steps, (s) => s.stateLabel), ['Desativada', 'Desativada', 'Desativada']);
  assert.ok(steps.every((s) => s.status !== 'done'));
});
