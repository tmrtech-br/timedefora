const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const source = fs.readFileSync(path.join(__dirname, '../src/lib/tuning.ts'), 'utf8');
const context = { exports: {}, URLSearchParams, Promise };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: {
  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText, context);
const { readTuning, applyJitterTarget, lockPointer } = context.exports;

function store() {
  const data = new Map();
  return { getItem: k => data.get(k) ?? null, setItem: (k, v) => data.set(k, v), removeItem: k => data.delete(k) };
}
const plain = value => ({ ...value });

test('MEL-0062: ajustes vêm desligados, ligam pela URL, persistem e desligam', () => {
  const s = store();
  assert.deepEqual(plain(readTuning('', s)), { jitterMs: null, rawMouse: false, separateAudio: false });
  assert.deepEqual(plain(readTuning('?atraso=40&mousedireto=1', s)), { jitterMs: 40, rawMouse: true, separateAudio: false });
  assert.deepEqual(plain(readTuning('', s)), { jitterMs: 40, rawMouse: true, separateAudio: false });
  assert.deepEqual(plain(readTuning('?atraso=off&mousedireto=off', s)), { jitterMs: null, rawMouse: false, separateAudio: false });
  assert.equal(readTuning('?atraso=abc', s).jitterMs, null);
  assert.equal(readTuning('?atraso=9999', s).jitterMs, null);
});

test('MEL-0062: alvo do buffer só é aplicado quando ligado e suportado', () => {
  const receiver = { jitterBufferTarget: null };
  applyJitterTarget(receiver, null);
  assert.equal(receiver.jitterBufferTarget, null);
  applyJitterTarget(receiver, 40);
  assert.equal(receiver.jitterBufferTarget, 40);
  const old = {};
  applyJitterTarget(old, 40);
  assert.deepEqual(Object.keys(old), []);
});

test('MEL-0062: mouse direto volta ao modo comum sem suporte', async () => {
  const calls = [];
  const element = { requestPointerLock: options => {
    calls.push(options ? 'direto' : 'comum');
    if (options) { const e = new context.Promise((_, no) => no({ name: 'NotSupportedError' })); return e; }
  } };
  vm.runInContext('0', context);
  lockPointer(element, false);
  lockPointer(element, true);
  await new Promise(r => setTimeout(r, 10));
  assert.deepEqual(calls, ['comum', 'direto', 'comum']);
});
