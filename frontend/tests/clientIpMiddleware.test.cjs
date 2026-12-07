const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const { NextRequest } = require('next/server');

test('middleware entrega headers sobrescritos ao rewrite /api sem publicar headers TDF', async () => {
  const signer = await import('../src/lib/server/clientIp.mjs');
  const source = fs.readFileSync(path.join(__dirname, '../src/middleware.ts'), 'utf8');
  const context = {
    exports: {},
    process: { env: { TDF_CLIENT_IP_SECRET: 'fixture-only-key' } },
    require: name => name === './lib/server/clientIp.mjs' ? signer : require(name),
  };
  vm.runInNewContext(ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText, context);
  const { middleware, config } = context.exports;
  assert.equal(config.matcher, '/api/:path*');
  assert.equal(config.runtime, 'nodejs');
  const response = middleware(new NextRequest('https://fixture.example/api/net/download?kb=64', {
    headers: {
      'x-vercel-forwarded-for': '198.51.100.11',
      'x-tdf-client-ip': '203.0.113.99',
      'x-tdf-client-sig': 'forged',
      'x-tdf-forged': 'untrusted',
      cookie: 'session=fixture',
    },
  }));
  assert.equal(response.headers.get('x-middleware-next'), '1');
  assert.equal(response.headers.get('x-middleware-request-x-tdf-client-ip'), '198.51.100.11');
  assert.match(response.headers.get('x-middleware-request-x-tdf-client-sig'), /^[a-f0-9]{64}$/);
  assert.equal(response.headers.get('x-middleware-request-x-tdf-forged'), null);
  assert.equal(response.headers.get('x-middleware-request-cookie'), 'session=fixture');
  assert.equal(response.headers.get('x-tdf-client-sig'), null);
  assert.equal(response.headers.get('x-tdf-client-ip'), null);
});
