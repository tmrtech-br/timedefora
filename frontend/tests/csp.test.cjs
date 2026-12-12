const { test } = require('node:test');
const assert = require('node:assert/strict');
const { randomBytes } = require('node:crypto');
const load = () => import('../src/lib/server/csp.mjs');

test('candidate only permits nonced scripts, denies handlers/eval and unknown origins', async () => {
  const { buildCandidateCsp } = await load();
  const nonce = randomBytes(32).toString('base64');
  const directives = Object.fromEntries(buildCandidateCsp(nonce).split('; ').map(d => {
    const [name, ...values] = d.split(' '); return [name, values];
  }));
  assert.deepEqual(directives['script-src'], ["'self'", `'nonce-${nonce}'`, "'strict-dynamic'"]);
  assert.deepEqual(directives['script-src-attr'], ["'none'"]);
  assert.deepEqual(directives['connect-src'], ["'self'", 'https://speed.cloudflare.com']);
  assert.deepEqual(directives['frame-src'], ['https://player.twitch.tv', 'https://player.kick.com']);
  assert.deepEqual(directives['img-src'], ["'self'", 'data:', 'blob:', 'https:']);
  assert.deepEqual(directives['media-src'], ["'self'", 'blob:']);
  assert.deepEqual(directives['font-src'], ["'self'"]);
  assert.deepEqual(directives['object-src'], ["'none'"]);
  assert.ok(directives['style-src'].includes("'unsafe-inline'"));
  assert.ok(!buildCandidateCsp(nonce).includes('report-uri'));
  assert.ok(!buildCandidateCsp(nonce).includes('report-sample'));
  assert.notEqual(buildCandidateCsp(randomBytes(32).toString('base64')), buildCandidateCsp(nonce));
});

test('rejects nonce directive injection and defaults to Report-Only', async () => {
  const { buildCandidateCsp, candidateHeaderName } = await load();
  for (const nonce of ['', undefined, "abc'; script-src *", 'a\r\nb', 'short']) {
    assert.throws(() => buildCandidateCsp(nonce), TypeError);
  }
  for (const flag of [undefined, '', '0', 'true', 'yes', ' 1']) {
    assert.equal(candidateHeaderName(flag, 'production'), 'Content-Security-Policy-Report-Only');
  }
  assert.equal(candidateHeaderName('1', 'development'), 'Content-Security-Policy-Report-Only');
  assert.equal(candidateHeaderName('1', 'production'), 'Content-Security-Policy');
});
