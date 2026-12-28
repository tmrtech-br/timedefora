const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const source = (file) => fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
const context = { exports: {} };
vm.runInNewContext(ts.transpileModule(source('lib/pollBackoff.ts'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, context);
const { nextPollMs } = context.exports;

test('Card 593: erro permanente para a consulta', () => {
  for (const status of [400, 401, 403, 404, 410, 422]) assert.equal(nextPollMs(2500, 2500, status), 0);
});

test('Card 593: falha passageira espaça até 30 s e sucesso volta ao normal', () => {
  let ms = 2500;
  const seen = [500, 503, 0, 429, 409, 500].map((status) => (ms = nextPollMs(ms, 2500, status)));
  assert.deepEqual(seen, [5000, 10000, 20000, 30000, 30000, 30000]);
  assert.equal(nextPollMs(ms, 2500, null), 2500);
  assert.equal(nextPollMs(0, 2500, 0), 5000);
});

test('Card 593: sala de espera e vídeo usam as regras', () => {
  const page = source('app/sessoes/[id]/page.tsx');
  assert.match(page, /nextPollMs\(ms, 2500, error \? error\.status : null\)/);
  assert.match(page, /Tentar de novo/);
  assert.match(source('components/ConsoleVideo.tsx'), /err\.code === 'console_unconfigured'/);
});
