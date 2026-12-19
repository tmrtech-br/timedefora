// Captura /checkout/<id> (pagamento) em todos os estados e janelas, em viewports Android/iPhone/desktop. API simulada, só leitura.
import { chromium, devices } from '@playwright/test';
import fs from 'node:fs';
const out = process.argv[2] || 'audit-out'; fs.mkdirSync(out, { recursive: true });
const DEV = [['android-360x800', 'Pixel 7', 360, 800], ['android-393x851', 'Pixel 7', 393, 851], ['android-412x915', 'Pixel 7', 412, 915],
  ['android-800x360', 'Pixel 7', 800, 360], ['android-915x412', 'Pixel 7', 915, 412], ['iphone13-390x844', 'iPhone 13', 390, 844], ['desktop-1366x768', 'Desktop Chrome', 1366, 768]];
const STATES = ['waiting', 'refused', 'expired', 'confirmed', 'modal-conexao', 'modal-termos'];
const USER = { id: 'u1', full_name: 'Teste', username: 'teste', roles: ['user'], status: 'active', email_verified: true, mfa_enabled: false, unread_notifications: 0 };
const POLICY = { title: 'Requisitos de conexão e pagamento', version: '1', body: 'Introdução do contrato de conexão.\n\n1. Conexão\nVocê precisa de pelo menos 50 Mbps de download e latência estável para jogar com boa qualidade. '.repeat(6) };
const browser = await chromium.launch(); const res = [];
for (const [name, dev, w, h] of DEV) for (const st of STATES) {
  const ctx = await browser.newContext({ ...devices[dev], viewport: { width: w, height: h }, screen: { width: w, height: h }, locale: 'pt-BR' });
  const page = await ctx.newPage();
  await page.route('**/api/**', (r) => {
    const p = new URL(r.request().url()).pathname; const now = new Date(); const base = st.startsWith('modal') ? 'waiting' : st;
    const rsv = { id: 'r1', code: 'RSV-ABC123', status: base === 'waiting' || base === 'refused' ? 'pending_payment' : base === 'expired' ? 'expired' : 'confirmed',
      game: { title: 'Jogo com um nome bem comprido para testar quebra', slug: 'jogo', cover_url: null }, console_name: 'PS5-01', mode: 'queue', minutes: 90,
      starts_at: new Date(+now + 3600e3).toISOString(), ends_at: new Date(+now + 9000e3).toISOString(), price_cents: 1990, discount_cents: 300, total_cents: 1690,
      hold_expires_at: new Date(+now + (base === 'expired' ? -5000 : 600e3)).toISOString(), server_time: now.toISOString(),
      payment: base === 'refused' ? { status: 'rejected' } : null, connection_policy: POLICY, refund_min_minutes: 30 };
    const j = p === '/api/me/session' ? { authenticated: true, user: USER } : p === '/api/maintenance' ? { state: 'off' }
      : p === '/api/features' ? { signup_enabled: true, card_payments_enabled: true, disabled_platforms: [], min_download_mbps: 50, max_rtt_ms: 100, max_jitter_ms: 30 }
      : p === '/api/health' ? { status: 'ok', database: true, env: 'test' } : p === '/api/me/notifications' ? { items: [], unread: 0 }
      : p === '/api/reservations/r1' ? rsv : [];
    return r.fulfill({ json: j });
  });
  await page.goto('http://127.0.0.1:3018/checkout/r1', { waitUntil: 'networkidle' }); await page.waitForTimeout(600);
  if (st === 'modal-conexao') { await page.getByRole('button', { name: /Abrir teste de conexão/ }).click(); await page.waitForTimeout(900); }
  if (st === 'modal-termos') { await page.getByRole('button', { name: POLICY.title }).first().click(); await page.waitForTimeout(500); }
  const m = await page.evaluate(() => {
    const cw = document.documentElement.clientWidth, ch = innerHeight; const bad = [];
    for (const el of document.querySelectorAll('body *')) { const b = el.getBoundingClientRect(); const s = getComputedStyle(el); if (!b.width || s.display === 'none' || s.visibility === 'hidden') continue; if (b.right > cw + 1 || b.left < -1) bad.push(el.tagName + '.' + String(el.className).slice(0, 25) + ' ' + Math.round(b.left) + '..' + Math.round(b.right)); }
    const dlg = document.querySelector('[role=dialog]'); const d = dlg && dlg.getBoundingClientRect();
    const small = [...document.querySelectorAll('main a, main button, [role=dialog] button, [role=dialog] a')].filter(e => { const b = e.getBoundingClientRect(); return b.width && (b.height < 44 || b.width < 44) && !(e.tagName === 'A' && e.closest('p,li')); }).map(e => (e.textContent || '').trim().slice(0, 20));
    return { sw: document.documentElement.scrollWidth, cw, bad: bad.slice(0, 5), small, dlg: d && { top: Math.round(d.top), bottom: Math.round(d.bottom), h: ch } };
  });
  res.push({ name, st, ...m });
  await page.screenshot({ path: `${out}/${name}_${st}.png`, fullPage: !st.startsWith('modal') });
  await ctx.close();
}
await browser.close();
for (const r of res) console.log(r.name, r.st, `sw${r.sw}/cw${r.cw}`, r.bad.join('|'), r.dlg ? `dlg ${r.dlg.top}-${r.dlg.bottom}/${r.dlg.h}` : '', 'small:', r.small.join(','));
