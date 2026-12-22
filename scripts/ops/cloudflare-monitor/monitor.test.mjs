import assert from 'node:assert/strict';
import { test } from 'node:test';
import { check, ENDPOINTS, run } from './monitor.mjs';

const [api, site] = ENDPOINTS;
const HEALTHY = '{"status":"ok","database":true}';
const wait = async () => {};

function fakeEnv() {
  const store = new Map();
  const env = {
    ALERT_FROM: 'monitor@example.invalid',
    ALERT_TO: 'owner@example.invalid',
    sent: [],
    writes: 0,
    MONITOR_STATE: {
      get: async (key) => (store.has(key) ? JSON.parse(store.get(key)) : null),
      put: async (key, value) => { env.writes++; store.set(key, value); },
    },
    EMAIL: { send: async (mail) => { env.sent.push(mail); } },
  };
  return env;
}

const fetchWith = (apiOk, siteOk) => async (url) => {
  const ok = url === api.url ? apiOk : siteOk;
  return new Response(ok ? HEALTHY : 'erro', { status: ok ? 200 : 502 });
};

test('queda avisa uma vez, volta avisa uma vez, sem repetir', async () => {
  const env = fakeEnv();
  const at = (apiOk) => run(env, { fetchFn: fetchWith(apiOk, true), wait });

  await at(true);
  assert.equal(env.sent.length, 0);
  assert.equal(env.writes, 0);

  await at(false);
  await at(false);
  assert.equal(env.sent.length, 1);
  assert.match(env.sent[0].subject, /FORA DO AR: API$/);
  assert.match(env.sent[0].text, /HTTP 502/);

  await at(true);
  await at(true);
  assert.equal(env.sent.length, 2);
  assert.match(env.sent[1].subject, /VOLTOU: API$/);
  assert.equal(env.writes, 2);
});

test('segundo serviço que cai gera aviso próprio', async () => {
  const env = fakeEnv();
  await run(env, { fetchFn: fetchWith(false, true), wait });
  await run(env, { fetchFn: fetchWith(false, false), wait });
  await run(env, { fetchFn: fetchWith(true, false), wait });
  assert.deepEqual(env.sent.map((m) => m.subject), [
    '[Time de Fora] FORA DO AR: API',
    '[Time de Fora] FORA DO AR: site',
    '[Time de Fora] VOLTOU: API',
  ]);
});

test('falha no envio não grava estado e tenta de novo', async () => {
  const env = fakeEnv();
  const send = env.EMAIL.send;
  env.EMAIL.send = async () => { throw new Error('smtp'); };
  await assert.rejects(run(env, { fetchFn: fetchWith(false, true), wait }));
  assert.equal(env.writes, 0);
  env.EMAIL.send = send;
  await run(env, { fetchFn: fetchWith(false, true), wait });
  assert.equal(env.sent.length, 1);
});

test('health degradado ou inválido é falha; site só exige 2xx', async () => {
  for (const body of ['{"status":"degraded","database":true}', '{"status":"ok","database":1}', 'null', 'not json']) {
    assert.notEqual(await check(api, { fetchFn: async () => new Response(body), wait }), null, body);
  }
  assert.equal(await check(api, { fetchFn: async () => new Response(HEALTHY), wait }), null);
  assert.equal(await check(site, { fetchFn: async () => new Response('OK'), wait }), null);
});

test('três tentativas com 10 s; erro passageiro não alerta', async () => {
  const waits = [];
  let calls = 0;
  const options = (fetchFn) => ({ fetchFn, wait: async (ms) => { waits.push(ms); } });
  assert.equal(await check(site, options(async () => { calls++; throw new TypeError('offline'); })), 'TypeError');
  assert.equal(calls, 3);
  assert.deepEqual(waits, [10_000, 10_000]);

  calls = 0;
  assert.equal(await check(site, options(async () => {
    if (++calls === 1) throw new TypeError('transitório');
    return new Response('OK');
  })), null);
  assert.equal(calls, 2);
});

test('simulação de falha derruba os dois sem acessar a rede', async () => {
  const env = fakeEnv();
  env.SIMULATE_FAILURE = '1';
  await run(env, { fetchFn: () => assert.fail('não devia acessar a rede'), wait });
  assert.equal(env.sent[0].subject, '[Time de Fora] FORA DO AR: API, site');
});
