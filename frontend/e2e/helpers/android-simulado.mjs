// Captura o pagamento simulado (/checkout/simulado/<id>) e o retorno (/checkout/retorno) em viewports Android, iPhone e desktop. API simulada, só leitura.
import { chromium, devices } from '@playwright/test';
import fs from 'node:fs';
const out = process.argv[2] || 'audit-out'; fs.mkdirSync(out, { recursive: true });
const DEV = [['android-360x800', 'Pixel 7', 360, 800], ['android-393x851', 'Pixel 7', 393, 851], ['android-412x915', 'Pixel 7', 412, 915],
  ['android-800x360', 'Pixel 7', 800, 360], ['android-915x412', 'Pixel 7', 915, 412], ['iphone13-390x844', 'iPhone 13', 390, 844], ['desktop-1366x768', 'Desktop Chrome', 1366, 768]];
const STATES = ['sim-pix', 'sim-pix-aprovado', 'sim-cartao', 'sim-erro', 'ret-pago', 'ret-pendente', 'ret-recusado', 'ret-expirado', 'ret-erro'];
const USER = { id: 'u1', full_name: 'Teste', username: 'teste', roles: ['user'], status: 'active', email_verified: true, mfa_enabled: false, unread_notifications: 0 };
const browser = await chromium.launch(); const res = [];
for (const [name, dev, w, h] of DEV) for (const st of STATES) {
  const ctx = await browser.newContext({ ...devices[dev], viewport: { width: w, height: h }, screen: { width: w, height: h }, locale: 'pt-BR' });
  const page = await ctx.newPage();
  await page.route('**/api/**', (r) => {
    const p = new URL(r.request().url()).pathname; const now = new Date();
    const rsv = (status, pay) => ({ id: 'r1', code: 'RSV-ABC123', status, game: { title: 'Jogo com um nome bem comprido para testar quebra', slug: 'jogo', cover_url: null }, console_name: 'PS5-01', mode: 'queue', minutes: 90,
      starts_at: new Date(+now + 3600e3).toISOString(), ends_at: new Date(+now + 9000e3).toISOString(), price_cents: 1990, discount_cents: 300, total_cents: 1690,
      hold_expires_at: new Date(+now + (status === 'pending_payment' ? 600e3 : -5000)).toISOString(), server_time: now.toISOString(), payment: pay });
    if (st === 'sim-erro' && p.startsWith('/api/payments/')) return r.fulfill({ status: 404, json: { detail: 'Pagamento não encontrado.' } });
    if (st === 'ret-erro' && p.startsWith('/api/reservations/')) return r.fulfill({ status: 500, json: { detail: 'Erro interno.' } });
    const j = p === '/api/me/session' ? { authenticated: true, user: USER } : p === '/api/maintenance' ? { state: 'off' }
      : p === '/api/features' ? { signup_enabled: true, card_payments_enabled: true, disabled_platforms: [] }
      : p === '/api/health' ? { status: 'ok', database: true, env: 'test', payments_simulated: true } : p === '/api/me/notifications' ? { items: [], unread: 0 }
      : p === '/api/payments/p1' ? { id: 'p1', status: st === 'sim-pix-aprovado' ? 'approved' : 'pending', method: st === 'sim-cartao' ? 'card' : 'pix', amount_cents: 1690, reservation_id: 'r1', code: 'RSV-ABC123', title: 'Jogo com um nome bem comprido para testar quebra', simulated: true }
      : p === '/api/reservations/r1' ? (st === 'ret-pago' ? rsv('confirmed', { status: 'approved' }) : st === 'ret-pendente' ? rsv('pending_payment', { status: 'pending' })
        : st === 'ret-recusado' ? rsv('pending_payment', { status: 'rejected' }) : rsv('expired', null)) : [];
    return r.fulfill({ json: j });
  });
  const url = st.startsWith('sim') ? '/checkout/simulado/p1' : '/checkout/retorno?reserva=r1';
  await page.goto('http://127.0.0.1:3018' + url, { waitUntil: 'networkidle' }); await page.waitForTimeout(700);
  const m = await page.evaluate(() => {
    const cw = document.documentElement.clientWidth, ch = innerHeight; const bad = [];
    for (const el of document.querySelectorAll('body *')) { const b = el.getBoundingClientRect(); const s = getComputedStyle(el); if (!b.width || s.display === 'none' || s.visibility === 'hidden') continue; if (b.right > cw + 1 || b.left < -1) bad.push(el.tagName + '.' + String(el.className).slice(0, 25) + ' ' + Math.round(b.left) + '..' + Math.round(b.right)); }
    const small = [...document.querySelectorAll('main a, main button, main textarea')].filter(e => { const b = e.getBoundingClientRect(); return b.width && (b.height < 44 || b.width < 44) && !(e.tagName === 'A' && e.closest('p,li')); }).map(e => ((e.textContent || e.getAttribute('aria-label') || '').trim().slice(0, 18)) + ' ' + Math.round(e.getBoundingClientRect().width) + 'x' + Math.round(e.getBoundingClientRect().height));
    return { sw: document.documentElement.scrollWidth, cw, bad: bad.slice(0, 6), small };
  });
  res.push({ name, st, ...m });
  await page.screenshot({ path: `${out}/${name}_${st}.png`, fullPage: true });
  await ctx.close();
}
await browser.close();
fs.writeFileSync(`${out}/report.json`, JSON.stringify(res, null, 1));
for (const r of res) if (!r.name.startsWith('desktop')) console.log(r.name, r.st, `sw${r.sw}/cw${r.cw}`, r.bad.join('|'), 'small:', r.small.join(','));
