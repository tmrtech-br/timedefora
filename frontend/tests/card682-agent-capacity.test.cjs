const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const Module = require('node:module');

const source = fs.readFileSync(path.join(__dirname, '../src/lib/agentCapacity.ts'), 'utf8');
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
const mod = new Module('agentCapacity');
mod._compile(compiled, 'agentCapacity.js');
const { recommendedAgents } = mod.exports;

test('selos independentes podem ficar juntos ou separados e marcam empates', () => {
  const a = { id: 'a', worst_free: 3, max_simultaneous_consoles: 4, linked_consoles: 3 };
  const b = { id: 'b', worst_free: 1, max_simultaneous_consoles: 6, linked_consoles: 2 };
  assert.deepEqual(recommendedAgents([a, b]), [
    { id: 'a', bestHours: true, mostConsoleSpace: false },
    { id: 'b', bestHours: false, mostConsoleSpace: true },
  ]);
  assert.deepEqual(recommendedAgents([a, { ...a, id: 'c' }]).map(x => [x.bestHours, x.mostConsoleSpace]), [[true, true], [true, true]]);
  assert.deepEqual(recommendedAgents([{ ...a, worst_free: 0, linked_consoles: 4 }])[0], { id: 'a', bestHours: false, mostConsoleSpace: false });
});
