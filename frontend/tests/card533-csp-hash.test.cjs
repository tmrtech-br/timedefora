// Card 533 etapa B: script-src sem 'unsafe-inline' (hash nas estáticas, nonce nas dinâmicas).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const { createHash } = require('node:crypto');
const ts = require('typescript');
const { NextRequest } = require('next/server');

const root = path.join(__dirname, '..');
const load = () => import('../scripts/csp-hashes.mjs');
const sha = s => `'sha256-${createHash('sha256').update(s).digest('base64')}'`;
const compile = file => ts.transpileModule(fs.readFileSync(path.join(root, file), 'utf8'),
  { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
const directive = (policy, name) => policy.split('; ').find(d => d.startsWith(name + ' '));

test('só scripts inline executáveis recebem hash, com quebra de linha normalizada', async () => {
  const { inlineScriptHashes } = await load();
  const html = '<script src="/a.js"></script><script type="application/ld+json">{}</script>'
    + '<script nonce="x">a()\r\nb()</script><script>c()</script>';
  assert.deepEqual(inlineScriptHashes(html), [sha('a()\nb()'), sha('c()')].sort());
});

test('o build falha se o HTML final tiver script sem hash', async () => {
  const { collectInlineHashes, uncoveredScripts } = await load();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'csp-'));
  const app = path.join(dir, 'server', 'app');
  fs.mkdirSync(path.join(app, 'admin'), { recursive: true });
  fs.writeFileSync(path.join(app, 'index.html'), '<script>home()</script>');
  fs.writeFileSync(path.join(app, 'admin', 'contas.html'), '<script>contas()</script>');
  fs.writeFileSync(path.join(app, '_not-found.html'), '<script>nf()</script>');
  const policy = collectInlineHashes(dir);
  assert.deepEqual(Object.keys(policy.routes).sort(), ['/', '/admin/contas']);
  assert.deepEqual(uncoveredScripts(policy, policy), []);
  fs.writeFileSync(path.join(app, 'index.html'), '<script>outro()</script>');
  assert.deepEqual(uncoveredScripts(policy, collectInlineHashes(dir)), ['/']);
  fs.rmSync(dir, { recursive: true });
});

test('lê também o layout do adaptador da Vercel', async () => {
  const { collectInlineHashes } = await load();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'csp-'));
  const out = path.join(dir, 'output', 'functions');
  fs.mkdirSync(out, { recursive: true });
  fs.writeFileSync(path.join(out, 'index.prerender-fallback.html'), '<script>home()</script>');
  fs.writeFileSync(path.join(out, '_not-found.prerender-fallback.html'), '<script>home()</script><script>nf()</script>');
  fs.writeFileSync(path.join(out, 'index.rsc.prerender-fallback.rsc'), 'x');
  const policy = collectInlineHashes(dir);
  assert.deepEqual(policy.routes, { '/': [sha('home()')] });
  assert.deepEqual(policy.fallback, [sha('home()'), sha('nf()')].sort());
  fs.rmSync(dir, { recursive: true });
});

test('falha fechado sem a página 404 ou com script do layout fora da política padrão', async () => {
  const { collectInlineHashes } = await load();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'csp-'));
  const app = path.join(dir, 'server', 'app');
  fs.mkdirSync(app, { recursive: true });
  fs.writeFileSync(path.join(app, 'index.html'), '<script>tema()</script>');
  fs.writeFileSync(path.join(app, '_global-error.html'), '<script>erro()</script>');
  assert.throws(() => collectInlineHashes(dir), /404=false/);
  const pages = path.join(dir, 'server', 'pages');
  fs.mkdirSync(pages);
  fs.writeFileSync(path.join(pages, '404.html'), '<script>nf()</script>');
  assert.throws(() => collectInlineHashes(dir), /layout fora da política/);
  fs.writeFileSync(path.join(pages, '404.html'), '<script>tema()</script>');
  assert.deepEqual(collectInlineHashes(dir).fallback, [sha('erro()'), sha('tema()')].sort());
  fs.rmSync(dir, { recursive: true });
});

async function rules(env) {
  const module = { exports: {} };
  const fixture = { fallback: ["'sha256-nf'"], routes: { '/': ["'sha256-home'"], '/entrar': ["'sha256-entrar'"] } };
  const fakeRequire = name => name === 'node:fs' ? { readFileSync: () => JSON.stringify(fixture) } : require(name);
  new Function('module', 'exports', 'require', 'process', compile('next.config.ts'))(module, module.exports, fakeRequire, { env });
  const list = await module.exports.default.headers();
  return source => list.filter(r => r.source === source)
    .flatMap(r => r.headers).filter(h => h.key === 'Content-Security-Policy').map(h => h.value);
}

test('com hashes, nenhuma regra de script-src usa unsafe-inline, exceto /jogos/:slug', async () => {
  const csp = await rules({ CSP_HASHES: '1', NODE_ENV: 'production' });
  for (const [source, hash] of [['/', 'home'], ['/entrar', 'entrar']]) {
    const value = csp(source).at(-1);
    assert.equal(directive(value, 'script-src'), `script-src 'self' 'sha256-${hash}'`);
    assert.equal(directive(value, 'script-src-attr'), "script-src-attr 'none'");
    assert.equal(directive(value, 'style-src'), "style-src 'self' 'unsafe-inline'");
    assert.equal(directive(value, 'connect-src'), "connect-src 'self' https://speed.cloudflare.com");
  }
  assert.equal(directive(csp('/:path*').at(-1), 'script-src'), "script-src 'self' 'sha256-nf'");
  assert.equal(directive(csp('/jogos/:slug')[0], 'script-src'), "script-src 'self' 'unsafe-inline'");
});

test('sem o build de hashes (dev ou CSP_HASHES=0) a política antiga continua igual', async () => {
  const csp = await rules({ CSP_HASHES: '0', NODE_ENV: 'production' });
  assert.equal(csp('/:path*').length, 1);
  assert.equal(directive(csp('/:path*')[0], 'script-src'), "script-src 'self' 'unsafe-inline'");
  assert.deepEqual(csp('/'), []);
});

async function proxyWith(env) {
  const csp = await import('../src/lib/server/csp.mjs');
  const context = {
    exports: {}, Headers, process: { env },
    require: name => name === './lib/server/csp.mjs' ? csp : name === './lib/server/clientIp.mjs' ? {} : require(name),
  };
  vm.runInNewContext(compile('src/proxy.ts'), context);
  return url => context.exports.proxy(new NextRequest('https://fixture.example' + url));
}

// Todas as page.tsx: estática = sem nonce (nonce ali pararia a tela); dinâmica = com nonce.
function appPages(dir = path.join(root, 'src', 'app')) {
  return fs.readdirSync(dir, { recursive: true }).map(f => '/' + String(f).replaceAll('\\', '/'))
    .filter(f => f.endsWith('/page.tsx')).map(f => f.slice(0, -'/page.tsx'.length) || '/');
}

test('o proxy põe nonce em todas as rotas dinâmicas e em nenhuma estática', async () => {
  const run = await proxyWith({ CSP_DEFAULT_HASHES: "'sha256-layout'" });
  for (const route of appPages()) {
    const dynamic = route.includes('[') && route !== '/jogos/[slug]';
    const policy = run(route.replace(/\[[^\]]+\]/g, 'abc-123')).headers.get('content-security-policy');
    if (!dynamic) { assert.equal(policy, null, route); continue; }
    assert.match(directive(policy, 'script-src'), /^script-src 'self' 'nonce-[A-Za-z0-9+/]+=*' 'sha256-layout'$/, route);
    assert.equal(directive(policy, 'script-src-attr'), "script-src-attr 'none'", route);
  }
});

test('nome de pasta sem page.tsx cai na rota dinâmica e também recebe nonce', async () => {
  const run = await proxyWith({ CSP_DEFAULT_HASHES: "'sha256-layout'" });
  for (const url of ['/admin/suporte', '/admin/aprovacoes', '/admin/usuarios']) {
    assert.match(run(url).headers.get('content-security-policy') ?? '', /'nonce-/, url);
  }
});

test('sem o build de hashes o proxy não muda as rotas dinâmicas', async () => {
  const run = await proxyWith({ CSP_DEFAULT_HASHES: '' });
  assert.equal(run('/checkout/abc').headers.get('content-security-policy'), null);
});
