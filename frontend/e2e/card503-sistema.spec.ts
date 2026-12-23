// Card 503 — A19 (manutenção e banco em tela própria) e A20 (qual preço vale). API sempre mockada.
import { expect, type Page, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

async function open(page: Page, url: string, data: Record<string, unknown> = {}, roles = ['superadmin']) {
  await installMockApi(page, makeUserSession(roles), async ({ route, path }) => {
    const key = Object.keys(data).find((k) => path.endsWith(k));
    if (!key) return false;
    await route.fulfill({ json: data[key] });
    return true;
  });
  await page.goto(url);
}

test('A19: manutenção e banco saem de Notificações e ganham tela própria', async ({ page }) => {
  const seen: string[] = [];
  page.on('request', (r) => seen.push(new URL(r.url()).pathname));
  await open(page, '/admin/notificacoes', { '/admin/notification-templates': [], '/admin/notification-deliveries': [],
    '/admin/db/connections': { limite_pooler: 15, em_uso: 2, maximo_desta_api: 5, por_estado: [], ociosas_antigas: 0, pools: [], diagnostico: [], minutos_padrao: 10 } });
  await expect(page.getByRole('heading', { name: 'Entregas de e-mail' })).toBeVisible();
  expect(seen.filter((p) => /maintenance$|db-connections/.test(p) && p.includes('/admin/'))).toHaveLength(0);
  await page.getByRole('link', { name: 'Manutenção e banco' }).click();
  await expect(page).toHaveURL(/\/admin\/sistema$/);
  await expect(page.getByRole('heading', { level: 1, name: 'Manutenção e banco' })).toBeVisible();
  await expect.poll(() => seen.some((p) => p.includes('/admin/') && /maintenance|connections/.test(p))).toBe(true);
});

test('A19: administrador não vê a tela no menu', async ({ page }) => {
  await open(page, '/admin/notificacoes', { '/admin/notification-templates': [], '/admin/notification-deliveries': [] }, ['admin']);
  await expect(page.getByRole('heading', { name: 'Entregas de e-mail' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Manutenção e banco' })).toHaveCount(0);
});

const rates = [{ console_id: 'c1', console_name: 'PS5 do dono', owner_username: 'maria', rate_unit: 'minute', rate_cents: 50, min_minutes: 10, max_minutes: 120, paused: false }];

for (const [general, text] of [[0, 'valem os pacotes abaixo'], [30, 'ficam sem efeito']] as const) {
  test(`A20: preços mostram qual vale (preço geral ${general})`, async ({ page }) => {
    await open(page, '/admin/precos', { '/admin/packages/owner-rates': { per_minute_cents: general, rates }, '/admin/packages': [], '/admin/games': [], '/admin/coupons': [] });
    const rule = page.getByRole('region', { name: 'Qual preço vale' });
    await expect(rule).toContainText('vale só o preço definido pelo proprietário');
    await expect(rule).toContainText(text);
    await expect(rule).toContainText(/R\$\s0,50 por minuto/);
  });
}
