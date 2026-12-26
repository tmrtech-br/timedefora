// Card 539: a fila atualiza a cada 30 s, pausa com a aba oculta e volta na hora ao foco/conexão.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const read = file => fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');

function setup({ visible = true, random = 0.5 } = {}) {
  let now = 0, next = 1;
  const timers = new Map();
  const events = () => {
    const listeners = new Map();
    return {
      addEventListener: (type, fn) => listeners.set(type, fn),
      removeEventListener: type => listeners.delete(type),
      emit: type => listeners.get(type)?.(),
      listeners,
    };
  };
  const document = { ...events(), visibilityState: visible ? 'visible' : 'hidden' };
  const window = events();
  const context = {
    exports: {}, document, window,
    Date: { now: () => now }, Math: Object.assign(Object.create(Math), { random: () => random }),
    setTimeout: (fn, ms) => { timers.set(next, { fn, at: now + ms }); return next++; },
    clearTimeout: id => timers.delete(id),
  };
  vm.runInNewContext(ts.transpileModule(read('lib/polling.ts'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText, context);
  const flush = () => new Promise(resolve => setImmediate(resolve));
  async function advance(ms) {
    const end = now + ms;
    for (;;) {
      await flush();
      const due = [...timers].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      timers.delete(due[0]);
      now = due[1].at;
      due[1].fn();
    }
    now = end;
    await flush();
  }
  return { startPolling: context.exports.startPolling, document, window, timers, advance };
}

test('espera o intervalo inteiro e repete sem acumular temporizadores', async () => {
  const env = setup();
  let calls = 0;
  env.startPolling(async () => { calls++; }, 30000);
  await env.advance(29999);
  assert.equal(calls, 0);
  await env.advance(1);
  assert.equal(calls, 1);
  await env.advance(90000);
  assert.equal(calls, 4);
  assert.equal(env.timers.size, 1);
});

test('jitter espalha os clientes em até 15% para cada lado', async () => {
  for (const [random, ms] of [[0, 25500], [1, 34500]]) {
    const env = setup({ random });
    let calls = 0;
    env.startPolling(() => { calls++; }, 30000);
    await env.advance(ms - 1);
    assert.equal(calls, 0);
    await env.advance(1);
    assert.equal(calls, 1);
  }
});

test('aba oculta não consulta; ao voltar consulta na hora, uma vez só', async () => {
  const env = setup();
  let calls = 0;
  env.startPolling(() => { calls++; }, 30000);
  env.document.visibilityState = 'hidden';
  env.document.emit('visibilitychange');
  await env.advance(300000);
  assert.equal(calls, 0);
  env.document.visibilityState = 'visible';
  env.document.emit('visibilitychange');
  env.window.emit('focus');
  env.window.emit('online');
  await env.advance(0);
  assert.equal(calls, 1);
});

test('conexão de volta e foco consultam na hora; pedido em andamento não duplica', async () => {
  const env = setup();
  let calls = 0, finish;
  env.startPolling(() => { calls++; return new Promise(resolve => { finish = resolve; }); }, 30000);
  await env.advance(5000);
  env.window.emit('online');
  await env.advance(5000);
  env.window.emit('focus');
  await env.advance(60000);
  assert.equal(calls, 1);
  finish();
  await env.advance(5000);
  env.window.emit('focus');
  await env.advance(0);
  assert.equal(calls, 2);
});

test('immediate consulta já, intervalo pode mudar e parar solta tudo', async () => {
  const env = setup();
  let calls = 0, interval = 10000;
  const stop = env.startPolling(() => { calls++; if (calls === 2) interval = 30000; }, () => interval, { immediate: true });
  await env.advance(0);
  assert.equal(calls, 1);
  await env.advance(10000);
  assert.equal(calls, 2);
  await env.advance(29999);
  assert.equal(calls, 2);
  stop();
  assert.equal(env.timers.size, 0);
  assert.equal(env.window.listeners.size + env.document.listeners.size, 0);
});

test('falha na consulta não interrompe o polling', async () => {
  const env = setup();
  let calls = 0;
  env.startPolling(async () => { calls++; throw new Error('rede'); }, 30000);
  await env.advance(90000);
  assert.equal(calls, 3);
});

test('tela da fila e aviso de manutenção usam 30 s e não mais 5 s', () => {
  const queues = read('app/minhas-filas/page.tsx');
  assert.match(queues, /useApi<QueuedReservation\[\]>\('\/me\/queues'\)/);
  assert.match(queues, /startPolling\(reload, 30_?000\)/);
  const gate = read('components/MaintenanceGate.tsx');
  assert.match(gate, /startPolling\(/);
  assert.doesNotMatch(gate, /setTimeout\(refresh, 5000\)/);
});
