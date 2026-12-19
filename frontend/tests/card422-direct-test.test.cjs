const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const source = fs.readFileSync(path.join(__dirname, '../src/lib/directTest.ts'), 'utf8');
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;

class ApiError extends Error { constructor(code) { super(code); this.code = code; } }

function load() {
  const exports = {};
  vm.runInNewContext(compiled, { exports, require: () => ({ ApiError, post: async () => ({}) }) });
  return exports.runDirectTest;
}

function harness(confirm) {
  const sent = [], posts = [];
  const channel = { readyState: 'open', send: (value) => sent.push(value) };
  const peer = {
    closed: false, iceGatheringState: 'complete',
    createDataChannel: () => channel,
    createOffer: async () => ({ type: 'offer', sdp: 'oferta' }),
    async setLocalDescription(description) { this.localDescription = description; },
    async setRemoteDescription(description) { this.remote = description; },
    close() { this.closed = true; },
  };
  const configs = [];
  const deps = {
    createPeer: (config) => { configs.push(config); return peer; },
    wait: async () => {},
    post: async (url, body) => {
      posts.push({ url, body });
      if (url.endsWith('/confirm')) return confirm(posts.filter((p) => p.url.endsWith('/confirm')).length);
      return { answer: 'resposta', nonce: 'codigo', probe: 'pedido' };
    },
  };
  return { deps, peer, sent, posts, configs };
}

test('passa quando a API confirma, depois de enviar o código pelo canal', async () => {
  const h = harness((n) => { if (n < 3) throw new ApiError('direct_test_pending'); return { proof: 'comprovante' }; });
  const result = await load()('r1', [{ urls: 'stun:exemplo:3478' }], h.deps);
  assert.equal(result.proof, 'comprovante');
  assert.equal(h.posts[0].url, '/reservations/r1/direct-test');
  assert.equal(h.posts[0].body.sdp, 'oferta');
  assert.equal(h.peer.remote.sdp, 'resposta');
  assert.ok(h.sent.every((value) => value === 'codigo') && h.sent.length >= 3);
  assert.equal(h.configs[0].iceServers[0].urls, 'stun:exemplo:3478');
  assert.ok(h.peer.closed);
});

test('rede que não conecta termina como falha, sem comprovante', async () => {
  const h = harness(() => { throw new ApiError('direct_test_pending'); });
  const result = await load()('r1', [], h.deps);
  assert.equal(result.failed, 'failed');
  assert.ok(h.peer.closed);
});

test('agente fora do ar termina como indisponível', async () => {
  const h = harness(() => { throw new ApiError('direct_test_unavailable'); });
  const result = await load()('r1', [], h.deps);
  assert.equal(result.failed, 'unavailable');
  assert.ok(h.peer.closed);
});
