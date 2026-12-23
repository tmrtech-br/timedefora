const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const { NextRequest } = require('next/server');

async function loadProxy(env = {}) {
  const signer = await import('../src/lib/server/clientIp.mjs');
  const csp = await import('../src/lib/server/csp.mjs');
  const source = fs.readFileSync(path.join(__dirname, '../src/proxy.ts'), 'utf8');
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

test('proxy entrega headers sobrescritos ao rewrite /api sem publicar headers TDF', async () => {
  const { proxy, config } = await loadProxy();
  assert.equal(config.matcher[0], '/api/:path*');
  const documents = new RegExp('^' + config.matcher[1] + '$');
  for (const route of ['/', '/entrar', '/checkout/fixture', '/jogos/game.with.dots']) assert.ok(documents.test(route));
  for (const route of ['/api/me', '/_next/static/app.js', '/assets/game.webp', '/catalogo/game.webp', '/logo.png']) assert.ok(!documents.test(route));
  // Next 16: proxy.ts sempre roda em Node.js e rejeita 'runtime' no config (build falha).
  assert.equal('runtime' in config, false);
  const response = proxy(new NextRequest('https://fixture.example/api/net/download?kb=64', {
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
  for (const [env, promoted] of [[{ CSP_REPORT_ONLY_NONCE: '1' }, false], [{ CSP_REPORT_ONLY_NONCE: '1', NODE_ENV: 'production', CSP_ENFORCE: '1' }, true]]) {
    const { proxy } = await loadProxy(env);
    const request = () => new NextRequest('https://fixture.example/entrar', {
      headers: { 'content-security-policy': "script-src * 'nonce-forged'", 'content-security-policy-report-only': 'script-src *' },
    });
    const response = proxy(request());
    const name = promoted ? 'content-security-policy' : 'content-security-policy-report-only';
    const policy = response.headers.get(name);
    assert.match(policy, /script-src 'self' 'nonce-[A-Za-z0-9+/]+=*' 'strict-dynamic'/);
    assert.ok(!policy.includes('forged'));
    assert.equal(response.headers.get('x-middleware-request-content-security-policy'), policy);
    assert.equal(response.headers.get('x-middleware-request-content-security-policy-report-only'), null);
    assert.equal(response.headers.get(promoted ? 'content-security-policy-report-only' : 'content-security-policy'), null);
    assert.equal(response.headers.get('cache-control'), 'private, no-store');
    assert.notEqual(proxy(request()).headers.get(name), policy);
    assert.equal(response.headers.get('x-tdf-client-sig'), null);
  }
});

test('flag de nonce desligada preserva passagem sem CSP candidata, nonce ou no-store', async () => {
  for (const flag of [undefined, '', '0', 'true', ' 1']) {
    const { proxy } = await loadProxy({ CSP_REPORT_ONLY_NONCE: flag, CSP_ENFORCE: '1', NODE_ENV: 'production' });
    const response = proxy(new NextRequest('https://fixture.example/termos'));
    assert.equal(response.headers.get('x-middleware-next'), '1');
    for (const header of ['content-security-policy', 'content-security-policy-report-only', 'cache-control', 'x-middleware-request-content-security-policy', 'x-middleware-override-headers']) {
      assert.equal(response.headers.get(header), null, `${header} must be absent with flag=${flag}`);
    }
  }
});

test('RootLayout chama connection somente com flag de nonce exata ligada', async () => {
  const source = fs.readFileSync(path.join(__dirname, '../src/app/layout.tsx'), 'utf8');
  for (const flag of [undefined, '', '0', 'true', '1']) {
    let connections = 0;
    const context = {
      exports: {}, URL,
      process: { env: { CSP_REPORT_ONLY_NONCE: flag } },
      require: name => {
        if (name === 'next/server') return { connection: async () => { connections++; } };
        if (name === 'react/jsx-runtime') return require(name);
        if (name === 'next/headers') return { headers: async () => ({ get: () => null }) };
        return { default: () => null, AuthProvider: () => null };
      },
    };
    vm.runInNewContext(ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
    }).outputText, context);
    await context.exports.default({ children: null });
    assert.equal(connections, flag === '1' ? 1 : 0, `connection count with flag=${flag}`);
  }
});
