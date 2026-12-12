// Built frontend only, loopback only, mocked API, no real user or hardware.
const { chromium } = require('@playwright/test');
const { spawn } = require('node:child_process');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');

async function main() {
  const base = 'http://127.0.0.1:3026';
  const enforcing = process.argv.includes('--enforce');
  // Never attach to an existing service, even on loopback.
  try { await fetch(base, { signal: AbortSignal.timeout(1000) }); throw new Error('Port 3026 already in use'); }
  catch (error) { if (error.message === 'Port 3026 already in use') throw error; }
  const server = spawn(process.execPath, [require.resolve('next/dist/bin/next'), 'start', '-H', '127.0.0.1', '-p', '3026'], {
    cwd: path.resolve(__dirname, '..'), env: { ...process.env, CSP_ENFORCE: enforcing ? '1' : '0' }, stdio: 'ignore', windowsHide: true,
  });
  let browser;
  try {
    let ready = false;
    for (let i = 0; i < 80; i++) {
      if (server.exitCode !== null) throw new Error('Local Next server exited');
      try { const r = await fetch(base + '/entrar', { signal: AbortSignal.timeout(1000) }); ready = r.ok; } catch {}
      if (ready) break;
      await delay(250);
    }
    assert.ok(ready, 'Built local server must start');
    browser = await chromium.launch({ headless: true });
    const context = await browser.newContext();
    context.setDefaultTimeout(10_000);
    context.setDefaultNavigationTimeout(20_000);
    // No API request reaches a backend; no third party resource is downloaded.
    await context.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== base) return route.abort();
      if (!url.pathname.startsWith('/api/')) return route.continue();
      let body;
      if (url.pathname === '/api/maintenance') body = { state: 'off' };
      else if (url.pathname === '/api/me/session') body = { authenticated: false };
      else if (url.pathname === '/api/features') body = { disabled_platforms: [], public_streams_enabled: false };
      else if (url.pathname === '/api/catalog/home') body = { featured: null, featured_games: [], live_queue: null };
      else return route.fulfill({ status: 404, json: { detail: 'CSP fixture: no resource' } });
      return route.fulfill({ json: body });
    });
    await context.addInitScript(() => {
      window.__cspViolations = [];
      document.addEventListener('securitypolicyviolation', e => {
        // Do not persist paths, query strings, samples, user data or the nonce.
        let source = e.blockedURI;
        if (/^https?:/.test(source)) source = new URL(source).origin;
        window.__cspViolations.push({ directive: e.effectiveDirective, source, disposition: e.disposition });
      });
    });
    const results = [];
    let previousNonce;
    for (const route of ['/', '/entrar', '/jogos', '/jogos/csp.fixture', '/checkout/csp-fixture', '/sessoes/csp-fixture', '/suporte/csp-fixture', '/jogar/csp-fixture']) {
      const page = await context.newPage();
      const response = await page.goto(base + route, { waitUntil: 'networkidle' });
      const headers = response.headers();
      if (!enforcing) {
        assert.equal(headers['content-security-policy'], [
          "default-src 'self'", "script-src 'self' 'unsafe-inline'", "style-src 'self' 'unsafe-inline'",
          "img-src 'self' data: blob: https:", "font-src 'self'", "connect-src 'self' https://speed.cloudflare.com",
          'frame-src https://player.twitch.tv https://player.kick.com', "frame-ancestors 'none'", "base-uri 'self'", "form-action 'self'",
        ].join('; '), 'Entire legacy enforcement remains unchanged');
      }
      const candidate = headers[enforcing ? 'content-security-policy' : 'content-security-policy-report-only'];
      assert.ok(candidate, 'Candidate header');
      assert.ok(!candidate.includes('unsafe-eval'));
      const nonce = candidate.match(/'nonce-([^']+)'/)[1];
      assert.notEqual(nonce, previousNonce, 'Nonce changes for each document');
      previousNonce = nonce;
      const scripts = await page.locator('script:not([type="application/ld+json"])').evaluateAll(nodes => nodes.map(n => n.nonce));
      assert.ok(scripts.length && scripts.every(n => n === nonce), 'Next hydration scripts carry the response nonce');
      const violations = await page.evaluate(() => window.__cspViolations);
      results.push({ route, finalPath: new URL(page.url()).pathname, coverage: route.includes('csp-fixture') ? 'anonymous auth guard only; authenticated flow pending' : 'public page with mocked API', violations });
      assert.deepEqual(violations, [], `Unexpected CSP violation on ${route}`);
      await page.close();
    }
    const page = await context.newPage();
    // Parser-inserted injection: strict-dynamic intentionally trusts scripts
    // created by trusted scripts, so appendChild from evaluate is not a probe.
    await page.route(base + '/entrar?csp-probe=1', async route => {
      const response = await route.fetch();
      const body = (await response.text()).replace('</head>', '<script>window.__cspProbe = true</script></head>');
      await route.fulfill({ response, body });
    });
    await page.goto(base + '/entrar?csp-probe=1', { waitUntil: 'networkidle' });
    await page.waitForFunction(() => window.__cspViolations.some(v => v.directive.startsWith('script-src')));
    assert.equal(await page.evaluate(() => window.__cspProbe), enforcing ? undefined : true, 'Probe only blocked in opt-in enforcement');
    const probeViolations = await page.evaluate(() => window.__cspViolations);
    assert.ok(probeViolations.some(v => v.disposition === (enforcing ? 'enforce' : 'report')));
    results.push({ route: '/entrar', coverage: `intentional parser-inserted inline script; mode=${enforcing ? 'enforce' : 'report'}`, violations: probeViolations });
    fs.mkdirSync(path.resolve(__dirname, '../test-results'), { recursive: true });
    fs.writeFileSync(path.resolve(__dirname, `../test-results/conf06-csp-${enforcing ? 'enforce' : 'report'}.json`), JSON.stringify(results, null, 2));
    console.log(JSON.stringify(results, null, 2));
  } finally {
    await browser?.close();
    server.kill();
  }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
