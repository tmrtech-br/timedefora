// Captura a tela de encerramento (/jogar/<id> encerrada) em viewports Android e iPhone. Só leitura, API simulada.
import { chromium, devices } from '@playwright/test';
import fs from 'node:fs';
const out = process.argv[2] || 'audit-out'; fs.mkdirSync(out, { recursive: true });
const DEV = [['android-360x800', 'Pixel 7', 360, 800], ['android-393x851', 'Pixel 7', 393, 851], ['android-412x915', 'Pixel 7', 412, 915],
  ['android-800x360', 'Pixel 7', 800, 360], ['android-915x412', 'Pixel 7', 915, 412], ['iphone13-390x844', 'iPhone 13', 390, 844], ['desktop-1366x768', 'Desktop Chrome', 1366, 768]];
const STATES = ['time_up', 'rated', 'failure', 'continuation_failed'];
const USER = { id: 'u1', full_name: 'Teste', username: 'teste', roles: ['user'], status: 'active', email_verified: true, mfa_enabled: false, unread_notifications: 0 };
const browser = await chromium.launch();
const res = [];
for (const [name, dev, w, h] of DEV) for (const st of STATES) {
  const base = dev === 'Desktop Chrome' ? devices['Desktop Chrome'] : devices[dev];
  const ctx = await browser.newContext({ ...base, viewport: { width: w, height: h }, screen: { width: w, height: h }, locale: 'pt-BR' });
  const page = await ctx.newPage();
  await page.addInitScript(() => sessionStorage.setItem('lp_input_layout', 'fake'));
  await page.route('**/api/**', (r) => {
    const p = new URL(r.request().url()).pathname; const now = new Date();
    if (r.request().method() !== 'GET' && !p.endsWith('/feedback')) return r.abort();
    const j = p === '/api/me/session' ? { authenticated: true, user: USER }
      : p === '/api/maintenance' ? { state: 'off' }
      : p === '/api/features' ? { signup_enabled: true, disabled_platforms: [] }
      : p === '/api/health' ? { status: 'ok', database: true, env: 'test' }
      : p === '/api/me/notifications' ? { items: [], unread: 0 }
      : p.endsWith('/sessions/layout') ? { id: 'layout', status: 'ended', game: 'Sessão de teste com um título de jogo comprido', slug: 'jogo-teste', console: 'PS5-01', reservation_id: 'res1',
          remaining_seconds: 0, server_time: now.toISOString(), contract_ends_at: now.toISOString(), input_device: 'gamepad', simulated: false, metrics: null,
          end_reason: st === 'failure' ? 'failure' : 'time_up', continued_by: st === 'continuation_failed' ? 'next1' : null }
      : p.endsWith('/sessions/layout/feedback') ? (st === 'rated' ? { can_rate: false, feedback: { rating: 4.5, comment: '' } } : { can_rate: true, feedback: null })
      : p.endsWith('/recovery') ? { minutes: 25, refund_cents: 1990, same_game: { game_id: 'g1', title: 'Jogo', starts_at: new Date(+now + 3600e3).toISOString(), console: 'PS5-02', console_id: 'c2' },
          other_games: [{ game_id: 'g2', title: 'Outro jogo com nome grande', starts_at: new Date(+now + 7200e3).toISOString(), console: 'PS5-03', console_id: 'c3' }], suggestions: [] }
      : [];
    return r.fulfill({ json: j });
  });
  await page.goto('http://127.0.0.1:3018/jogar/layout', { waitUntil: 'networkidle' }); await page.waitForTimeout(700);
  if (st === 'time_up') { const star = page.locator('form label, form button').first(); }
  const m = await page.evaluate(() => {
    const cw = document.documentElement.clientWidth, ch = innerHeight; const bad = [];
    for (const el of document.querySelectorAll('body *')) { const b = el.getBoundingClientRect(); const s = getComputedStyle(el); if (!b.width || s.display === 'none' || s.visibility==='hidden') continue; if (b.right > cw + 1 || b.left < -1) bad.push(el.tagName + '.' + String(el.className).slice(0, 25) + ' ' + Math.round(b.left) + '..' + Math.round(b.right)); }
    const btns = [...document.querySelectorAll('.session-over a, .session-over button, .session-over input, .session-over textarea')].map(e => { const b = e.getBoundingClientRect(); return { t: (e.textContent || e.tagName).trim().slice(0, 18), w: Math.round(b.width), h: Math.round(b.height), cut: b.bottom > document.documentElement.scrollHeight }; });
    const so = document.querySelector('.session-over')?.getBoundingClientRect();
    return { sw: document.documentElement.scrollWidth, cw, bad: bad.slice(0, 5), small: btns.filter(b => b.h < 44 || b.w < 44), docH: document.documentElement.scrollHeight, ch, overTop: so && Math.round(so.top), overH: so && Math.round(so.height), vv: visualViewport.height };
  });
  res.push({ name, st, ...m });
  await page.screenshot({ path: `${out}/${name}_${st}.png`, fullPage: true });
  await ctx.close();
}
await browser.close();
fs.writeFileSync(`${out}/report.json`, JSON.stringify(res, null, 1));
for (const r of res) console.log(r.name, r.st, `sw${r.sw}/cw${r.cw}`, r.bad.join('|'), 'small:', r.small.map(s => `${s.t}(${s.w}x${s.h})`).join(','), `doc${r.docH} ch${r.ch}`);
