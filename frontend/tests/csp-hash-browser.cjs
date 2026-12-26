// Card 533 etapa B. Depois de `npm run build`: node tests/csp-hash-browser.cjs
// Com CSP_BASE_URL aponta para um preview já publicado (CSP_SHARE_URL libera a proteção da Vercel).
// Toda chamada /api é simulada: não há backend, sessão real nem escrita.
const { chromium } = require('@playwright/test');
const { spawn } = require('node:child_process');
const assert = require('node:assert/strict');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');

const STATIC = ['/', '/jogos', '/entrar', '/cadastrar', '/como-funciona', '/alugue-seu-console', '/suporte', '/termos',
  '/privacidade', '/politica-cancelamento', '/minhas-filas', '/pagamentos', '/sessoes', '/perfil', '/proprietario',
  '/admin', '/checkout/retorno', '/sessoes/historico', '/rota-que-nao-existe'];
const DYNAMIC = ['/checkout/csp', '/checkout/simulado/csp', '/sessoes/csp', '/suporte/csp', '/jogar/csp',
  '/admin/aprovacoes', '/admin/suporte', '/admin/suporte/csp'];
const SLUG = ['/jogos/jogo.de.teste'];

async function main() {
  const external = process.env.CSP_BASE_URL;
  const base = external || 'http://127.0.0.1:3027';
  const server = external ? null : spawn(process.execPath, [require.resolve('next/dist/bin/next'), 'start', '-H', '127.0.0.1', '-p', '3027'],
    { cwd: path.resolve(__dirname, '..'), stdio: 'ignore', windowsHide: true });
  let browser;
  try {
    if (server) {
      let ready = false;
      for (let i = 0; i < 80 && !ready; i++) {
        try { ready = (await fetch(base + '/entrar', { signal: AbortSignal.timeout(1000) })).ok; } catch {}
        if (!ready) await delay(250);
      }
      assert.ok(ready && server.exitCode === null, 'servidor local');
    }
    browser = await chromium.launch();
    const context = await browser.newContext();
    if (process.env.CSP_SHARE_URL) {
      const page = await context.newPage();
      await page.goto(process.env.CSP_SHARE_URL);
      await page.close();
    }
    await context.route('**/api/**', route => {
      const { pathname } = new URL(route.request().url());
      const body = pathname === '/api/maintenance' ? { state: 'off' }
        : pathname === '/api/me/session' ? { authenticated: false }
        : pathname === '/api/features' ? { disabled_platforms: [], public_streams_enabled: false }
        : pathname === '/api/catalog/home' ? { featured: null, featured_games: [], live_queue: null } : null;
      return body ? route.fulfill({ json: body }) : route.fulfill({ status: 404, json: { detail: 'fixture' } });
    });
    await context.addInitScript(() => {
      window.__csp = [];
      document.addEventListener('securitypolicyviolation', e => window.__csp.push(`${e.effectiveDirective} ${e.blockedURI.split('?')[0]}`));
    });
    const failures = [];
    for (const route of [...STATIC, ...DYNAMIC, ...SLUG]) {
      const page = await context.newPage();
      const response = await page.goto(base + route, { waitUntil: 'networkidle' });
      const headers = response.headers();
      const script = (headers['content-security-policy'] || '').split('; ').find(d => d.startsWith('script-src ')) || '';
      // A toolbar da Vercel (vercel.live) só é injetada em preview e é bloqueada de propósito.
      const violations = (await page.evaluate(() => window.__csp)).filter(v => !external || !v.includes('https://vercel.live/'));
      // Hidratou: o React anexa as propriedades internas aos nós.
      const hydrated = await page.evaluate(() => [...document.querySelectorAll('body *')].some(n => Object.keys(n).some(k => k.startsWith('__react'))));
      const unsafe = script.includes("'unsafe-inline'");
      console.log(`${response.status()} ${route} cdn=${headers['x-vercel-cache'] || '-'} ${unsafe ? 'unsafe-inline' : script.includes('nonce-') ? 'nonce' : 'hash'} violacoes=${violations.length}`);
      if (unsafe !== SLUG.includes(route)) failures.push(`${route}: script-src inesperado (${script.slice(0, 80)})`);
      if (violations.length) failures.push(`${route}: ${violations.join(', ')}`);
      if (!hydrated) failures.push(`${route}: não hidratou`);
      if (!SLUG.includes(route)) {
        // Sonda: um manipulador inline injetado não pode executar.
        await page.evaluate(() => { const d = document.createElement('div'); d.setAttribute('onclick', 'window.__probe=1'); document.body.append(d); d.click(); });
        if (await page.evaluate(() => window.__probe)) failures.push(`${route}: script inline injetado executou`);
      }
      await page.close();
    }
    assert.deepEqual(failures, []);
  } finally {
    await browser?.close();
    server?.kill();
  }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
