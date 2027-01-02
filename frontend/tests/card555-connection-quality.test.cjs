// Card 555: indicador de qualidade da conexão sem falso alarme.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const context = { exports: {} };
vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src/lib/connectionQuality.ts'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText, context);
const { nextQuality, advanceQuality, readQualityPreference, writeQualityPreference, INITIAL_QUALITY, QUALITY_TIPS } = context.exports;

const good = { rtt_ms: 40, jitter_ms: 5, fps: 60 };
const slow = { rtt_ms: 150, jitter_ms: 5, fps: 60 };
const awful = { rtt_ms: 300, jitter_ms: 5, fps: 60 };
/** Aplica as amostras e devolve o nível depois de cada uma. */
function run(samples, state = INITIAL_QUALITY) {
  const levels = [];
  for (const s of samples) { state = nextQuality(state, s); levels.push(state.level); }
  return { levels, state };
}
const times = (n, s) => Array.from({ length: n }, () => s);

test('conexão boa nunca alarma', () => {
  const { levels } = run(times(60, good));
  assert.deepEqual([...new Set(levels)], [null, 'good']);
});

test('primeiros segundos não alarmam, mesmo ruins', () => {
  assert.deepEqual([...new Set(run(times(5, awful)).levels)], [null]);
});

test('pico isolado não alarma', () => {
  const { levels } = run([...times(10, good), awful, ...times(3, good), awful, ...times(5, good)]);
  assert.ok(!levels.includes('unstable') && !levels.includes('weak'), levels.join());
});

test('queda sustentada alarma com o nível e a causa certos', () => {
  const unstable = run([...times(8, good), ...times(5, slow)]).state;
  assert.equal(unstable.level, 'unstable');
  assert.equal(unstable.cause, 'delay');
  assert.equal(run([...times(8, good), ...times(5, awful)]).state.level, 'weak');
  const jitter = run([...times(8, good), ...times(5, { ...good, jitter_ms: 40 })]).state;
  assert.equal(jitter.cause, 'jitter');
  const fps = run([...times(8, good), ...times(5, { ...good, fps: 10 })]).state;
  assert.deepEqual([fps.level, fps.cause], ['weak', 'fps']);
  for (const cause of ['delay', 'jitter', 'fps']) assert.ok(QUALITY_TIPS[cause]);
});

test('não oscila em volta do limite e só volta a boa depois de estabilizar', () => {
  const bad = run([...times(8, good), ...times(5, slow)]).state;
  const around = { ...good, rtt_ms: 110 };                    // abaixo de entrar (120), acima de sair (100)
  assert.deepEqual([...new Set(run(times(10, around), bad).levels)], ['unstable']);
  const back = run(times(5, good), bad).levels;
  assert.deepEqual(back, ['unstable', 'unstable', 'unstable', 'unstable', 'good']);
});

test('amostra sem medição é ignorada', () => {
  const bad = run([...times(8, good), ...times(5, slow)]).state;
  assert.equal(nextQuality(bad, { rtt_ms: null, jitter_ms: null, fps: null }), bad);
});

test('a dica não troca a cada amostra quando atraso e jitter se alternam', () => {
  const jittery = { ...good, jitter_ms: 40 };
  let { state } = run([...times(8, good), ...times(5, slow)]);
  const causes = [];
  for (let i = 0; i < 12; i += 1) { state = nextQuality(state, i % 2 ? slow : jittery); causes.push(state.cause); }
  assert.deepEqual([...new Set(causes)], ['delay']);
  assert.equal(run(times(6, jittery), state).state.cause, 'jitter');   // o atraso sumiu da janela: troca
});

test('sem vídeo ao vivo recomeça; aba escondida não conta', () => {
  const bad = run([...times(8, good), ...times(5, slow)]).state;
  assert.equal(advanceQuality(bad, null, false), INITIAL_QUALITY);
  assert.equal(advanceQuality(bad, good, true), bad);
  assert.equal(advanceQuality(bad, slow, false).seen, bad.seen + 1);
});

test('preferência inicia desligada, lembra escolha e sem armazenamento fica desligada', () => {
  const data = new Map();
  const store = () => ({ getItem: (k) => data.get(k) ?? null, setItem: (k, v) => data.set(k, v) });
  const broken = () => { throw new Error('bloqueado'); };
  assert.equal(readQualityPreference(store), false);
  writeQualityPreference(store, true);
  assert.equal(readQualityPreference(store), true);
  writeQualityPreference(store, false);
  assert.equal(readQualityPreference(store), false);
  assert.equal(readQualityPreference(broken), false);
  writeQualityPreference(broken, true);
});
