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

test('linha do tempo recorta faixas e mostra lacunas, lotação e excesso', () => {
  const { offerTimeline } = mod.exports;
  const date = hours => new Date(Date.UTC(2026, 11, 2, hours)).toISOString();
  const bands = [
    { starts_at: date(9), ends_at: date(10), consoles: ['a'] },
    { starts_at: date(10), ends_at: date(11), consoles: ['a', 'b'] },
    { starts_at: date(11), ends_at: date(12), consoles: ['a', 'b', 'c'] },
  ];
  const result = offerTimeline(bands, 2, Date.parse(date(8)), Date.parse(date(13)), Date.parse(date(8)));
  assert.deepEqual(result.map(x => x.kind), ['idle', 'free', 'full', 'excess', 'idle']);
  assert.deepEqual(result.map(x => x.remaining), [2, 1, 0, -1, 2]);
  assert.equal(offerTimeline(bands, 2, Date.parse(date(8)), Date.parse(date(9)), Date.parse(date(10))).length, 0);
  assert.equal(offerTimeline(bands, 2, Date.parse(date(8)), Date.parse(date(10)), Date.parse(date(9)))[0].start, Date.parse(date(9)));
});

test('resumo diário usa o pior caso de cada faixa do console', () => {
  const { dailyOfferTimeline } = mod.exports;
  const bands = [
    { starts_at: '2026-12-02T08:00:00-03:00', ends_at: '2026-12-02T10:00:00-03:00', offered: 1 },
    { starts_at: '2026-12-03T09:00:00-03:00', ends_at: '2026-12-03T11:00:00-03:00', offered: 3 },
  ];
  assert.deepEqual(dailyOfferTimeline(bands), [
    { start: 480, end: 540, offered: 1 }, { start: 540, end: 660, offered: 3 },
  ]);
});
