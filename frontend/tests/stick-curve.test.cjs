const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const ts = require('typescript');
const vm = require('node:vm');

const source = fs.readFileSync(require('node:path').join(__dirname, '../src/lib/stick-curve.ts'), 'utf8');
const context = { exports: {} };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, context);
const { applyStickCurve, mapStickAxes, roundStickAxis } = context.exports;

test('applyStickCurve zera valores dentro da zona morta de 0,06', () => {
  assert.equal(applyStickCurve(0), 0);
  assert.equal(applyStickCurve(0.06), 0);
  assert.equal(applyStickCurve(-0.06), 0);
  assert.equal(applyStickCurve(0.03), 0);
  assert.equal(applyStickCurve(-0.059), 0);
  assert.equal(applyStickCurve(Number.NaN), 0);
});

test('applyStickCurve aplica potencia 1,5 mantendo sinal e limites [-1, 1]', () => {
  assert.equal(applyStickCurve(1), 1);
  assert.equal(applyStickCurve(-1), -1);
  assert.equal(applyStickCurve(1.4), 1);
  assert.equal(applyStickCurve(-1.4), -1);

  const pos = applyStickCurve(0.53);
  const expected = Math.pow((0.53 - 0.06) / (1 - 0.06), 1.5);
  assert.ok(Math.abs(pos - expected) < 1e-9);

  const neg = applyStickCurve(-0.53);
  assert.ok(Math.abs(neg + expected) < 1e-9);
});

test('mapStickAxes mantem stick esquerdo linear e aplica curva no stick direito', () => {
  assert.deepEqual([...mapStickAxes('left', 0.04, -0.5)], [0.04, -0.5]);
  assert.deepEqual([...mapStickAxes('right', 0.04, -0.53)], [0, -0.35]);
  assert.deepEqual([...mapStickAxes('right', 1, -1)], [1, -1]);
  assert.equal(roundStickAxis(-0.001), 0);
});
