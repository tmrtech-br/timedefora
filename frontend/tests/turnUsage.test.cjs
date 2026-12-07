const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const exports_ = {};
vm.runInNewContext(ts.transpileModule(fs.readFileSync('src/lib/ice-diagnostics.ts', 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
}).outputText, { exports: exports_, setTimeout, clearTimeout });

test('uso só inclui relay selecionado e bytes de vídeo, nunca credencial', () => {
  const report = new Map([
    ['t', { type: 'transport', selectedCandidatePairId: 'p' }],
    ['p', { type: 'candidate-pair', localCandidateId: 'l', remoteCandidateId: 'r' }],
    ['l', { candidateType: 'host', credential: 'fake-password' }],
    ['r', { candidateType: 'relay', username: 'fake-user' }],
    ['v', { type: 'inbound-rtp', kind: 'video', bytesReceived: 123 }],
    ['a', { type: 'inbound-rtp', kind: 'audio', bytesReceived: 999 }],
  ]);
  assert.deepEqual(JSON.parse(JSON.stringify(exports_.summarizeTurnUsage(report))), { via_relay: true, bytes: 123 });
  report.get('r').candidateType = 'srflx';
  assert.equal(exports_.summarizeTurnUsage(report).via_relay, false);
  assert.equal(exports_.summarizeTurnUsage(null), null);
});
