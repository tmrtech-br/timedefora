const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const { NextRequest } = require('next/server');

async function loadMiddleware(env = {}) {
  const signer = await import('../src/lib/server/clientIp.mjs');
  const csp = await import('../src/lib/server/csp.mjs');
  const source = fs.readFileSync(path.join(__dirname, '../src/middleware.ts'), 'utf8');
  const context = {
    exports: {},
    Headers,
    process: { env: { TDF_CLIENT_IP_SECRET: 'fixture-only-key', ...env } },
    require: name => name === './lib/server/clientIp.mjs' ? signer : name === './lib/server/csp.mjs' ? csp : require(name),
  };
  vm.runInNewContext(ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText, context);
  return context.exports;
}

test('middleware entrega headers sobrescritos ao rewrite /api sem publicar headers TDF', async () => {
  const { middleware, config } = await loadMiddleware();
  assert.equal(config.matcher[0], '/api/:path*');
  const documents = new RegExp('^' + config.matcher[1] + '$');
  for (const route of ['/', '/entrar', '/checkout/fixture', '/jogos/game.with.dots']) assert.ok(documents.test(route));
  for (const route of ['/api/me', '/_next/static/app.js', '/assets/game.webp', '/catalogo/game.webp', '/logo.png']) assert.ok(!documents.test(route));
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
  assert.equal(response.headers.get('content-security-policy-report-only'), null);
});

test('documentos sobrescrevem CSP forjada, isolam nonce por request e so promovem por opt-in', async () => {
  for (const [env, promoted] of [[{}, false], [{ NODE_ENV: 'production', CSP_ENFORCE: '1' }, true]]) {
    const { middleware } = await loadMiddleware(env);
    const request = () => new NextRequest('https://fixture.example/entrar', {
      headers: { 'content-security-policy': "script-src * 'nonce-forged'", 'content-security-policy-report-only': 'script-src *' },
    });
    const response = middleware(request());
    const name = promoted ? 'content-security-policy' : 'content-security-policy-report-only';
    const policy = response.headers.get(name);
    assert.match(policy, /script-src 'self' 'nonce-[A-Za-z0-9+/]+=*' 'strict-dynamic'/);
    assert.ok(!policy.includes('forged'));
    assert.equal(response.headers.get('x-middleware-request-content-security-policy'), policy);
    assert.equal(response.headers.get('x-middleware-request-content-security-policy-report-only'), null);
    assert.equal(response.headers.get(promoted ? 'content-security-policy-report-only' : 'content-security-policy'), null);
    assert.equal(response.headers.get('cache-control'), 'private, no-store');
    assert.notEqual(middleware(request()).headers.get(name), policy);
    assert.equal(response.headers.get('x-tdf-client-sig'), null);
  }
});
