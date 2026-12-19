import { devices, expect, test, type Page } from '@playwright/test';

// Card 400 (2ª parte): pagamento simulado e retorno do checkout no Android/Chrome.
test.use({ ...devices['Pixel 7'] });

const USER = { id: 'u1', full_name: 'Teste', username: 'teste', roles: ['user'], status: 'active', email_verified: true, mfa_enabled: false, unread_notifications: 0 };
const TITLE = 'Jogo com um nome bem comprido para testar quebra';

async function mock(page: Page, method: 'pix' | 'card') {
  await page.route('**/api/**', (route) => {
    const p = new URL(route.request().url()).pathname; const now = new Date();
    const json = p === '/api/me/session' ? { authenticated: true, user: USER } : p === '/api/maintenance' ? { state: 'off' }
      : p === '/api/features' ? { signup_enabled: true, disabled_platforms: [] } : p === '/api/health' ? { status: 'ok', database: true, env: 'test', payments_simulated: true }
      : p === '/api/me/notifications' ? { items: [], unread: 0 }
      : p === '/api/payments/p1' ? { id: 'p1', status: 'pending', method, amount_cents: 1690, reservation_id: 'r1', code: 'RSV-ABC123', title: TITLE, simulated: true }
      : p === '/api/reservations/r1' ? { id: 'r1', code: 'RSV-ABC123', status: 'pending_payment', game: { title: TITLE, slug: 'jogo', cover_url: null }, console_name: 'PS5-01', mode: 'queue', minutes: 90,
          starts_at: new Date(+now + 3600e3).toISOString(), ends_at: new Date(+now + 9000e3).toISOString(), price_cents: 1990, discount_cents: 300, total_cents: 1690,
          hold_expires_at: new Date(+now + 600e3).toISOString(), server_time: now.toISOString(), payment: { status: 'pending' } }
      : [];
    return route.fulfill({ json });
  });
}

for (const vp of [{ width: 360, height: 800 }, { width: 393, height: 851 }, { width: 412, height: 915 }, { width: 800, height: 360 }, { width: 915, height: 412 }]) {
  test(`card 400: pagamento simulado cabe e tem toque de 44 px em ${vp.width}x${vp.height}`, async ({ page }) => {
    await page.setViewportSize(vp);
    await mock(page, 'pix');
    await page.goto('/checkout/simulado/p1');
    await expect(page.getByRole('heading', { name: 'Pagamento SIMULADO' })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    const actions = await page.locator('main .btn').all();
    expect(actions.length).toBeGreaterThanOrEqual(3);
    for (const el of actions) {
      const b = (await el.boundingBox())!;
      expect(b.height).toBeGreaterThanOrEqual(44);
      expect(b.x + b.width).toBeLessThanOrEqual(vp.width);
    }
    // a chave Pix aparece inteira, sem rolagem interna
    const area = page.locator('#sim-chave');
    expect(await area.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeLessThanOrEqual(1);
    if (vp.width <= 560) {
      const sim = page.getByRole('button', { name: 'Simular pagamento aprovado' });
      const refuse = page.getByRole('button', { name: 'Simular recusa' });
      expect((await sim.boundingBox())!.width).toBeCloseTo((await refuse.boundingBox())!.width, 0);
    }
  });
}

test('card 400: pagamento simulado no cartão (sem QR) e retorno do pagamento cabem em 360 px', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 });
  await mock(page, 'card');
  await page.goto('/checkout/simulado/p1');
  await expect(page.getByRole('heading', { name: 'Pagamento SIMULADO' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  await page.goto('/checkout/retorno?reserva=r1');
  await expect(page.getByRole('heading', { name: 'Seu pagamento' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  const links = await page.locator('main a.btn').all();
  expect(links.length).toBeGreaterThan(0);
  for (const el of links) expect((await el.boundingBox())!.height).toBeGreaterThanOrEqual(44);
});
