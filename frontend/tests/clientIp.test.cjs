const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createHmac } = require('node:crypto');

const load = () => import('../src/lib/server/clientIp.mjs');
const secret = 'fixture-only-not-a-production-key';
const now = 1800000000;

test('proxy sobrescreve dados forjados e assina primeiro salto entregue pela Vercel', async () => {
  const { signedClientHeaders } = await load();
  const input = new Headers({
    'x-vercel-forwarded-for': '198.51.100.11, 10.0.0.1',
    'x-forwarded-for': '203.0.113.99',
    'X-TDF-Client-IP': '203.0.113.99',
    'X-TDF-Client-TS': '1', 'X-TDF-Client-Sig': 'forged',
    'X-TDF-Other': 'untrusted', cookie: 'session=fixture',
  });
  const headers = signedClientHeaders(input, secret, now);
  assert.equal(headers.get('x-tdf-client-ip'), '198.51.100.11');
  assert.equal(headers.get('x-tdf-client-ts'), String(now));
  assert.equal(headers.get('x-tdf-client-sig'), createHmac('sha256', secret).update(`198.51.100.11|${now}`).digest('hex'));
  assert.equal(headers.get('x-tdf-other'), null);
  assert.equal(headers.get('cookie'), 'session=fixture');
  assert.equal(input.get('x-tdf-client-sig'), 'forged');
});

test('redes distintas e IPv6 usam IPs e assinaturas distintos com fallback XFF', async () => {
  const { signedClientHeaders } = await load();
  const outputs = ['198.51.100.11', '203.0.113.22', '2001:db8::1'].map(ip => {
    const headers = signedClientHeaders(new Headers({ 'x-forwarded-for': `${ip}, 10.0.0.1` }), secret, now);
    assert.equal(headers.get('x-tdf-client-ip'), ip);
    return headers.get('x-tdf-client-sig');
  });
  assert.equal(new Set(outputs).size, 3);
});

test('sem segredo ou IP valido remove todos os X-TDF recebidos e nao assina', async () => {
  const { signedClientHeaders } = await load();
  for (const [ip, key] of [['198.51.100.1', ''], ['', secret], ['bad', secret], ['999.1.1.1', secret], ['fe80::1%eth0', secret]]) {
    const headers = signedClientHeaders(new Headers({ 'x-forwarded-for': ip, 'x-tdf-client-ip': 'forged', 'x-tdf-client-ts': '1', 'x-tdf-client-sig': 'forged' }), key, now);
    assert.equal([...headers.keys()].some(name => name.startsWith('x-tdf-')), false);
  }
});
