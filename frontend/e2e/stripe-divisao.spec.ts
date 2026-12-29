import { expect, test } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';

const me = { authenticated: true, user: { id: 'a', username: 'chefe', roles: ['superadmin'], mfa_enabled: true, mfa_verified: true, permission_overrides: {} } };
const sale = { payment_id: 'p1', reservation_code: 'R-TESTE', total_cents: 900, refunded_cents: 0, owner_cents: 300, streamer_cents: 100,
  platform_cents: 500, excess_cents: 0, divergences: [], owner_username: 'dono', streamer_username: 'fulana', hold: null, eligible: true, transfers: [] as unknown[] };

test('mostra a divisão, confirma e transfere uma vez; cabe no celular', async ({ page }) => {
  let posts = 0;
  await installMockApi(page, me, async ({ route, path }) => {
    if (path === '/api/admin/stripe-splits') {
      await route.fulfill({ json: [posts ? { ...sale, transfers: [{ status: 'created', amount_cents: 300, reason: null }, { status: 'created', amount_cents: 100, reason: null }] } : sale] });
      return true;
    }
    if (path === '/api/admin/stripe-splits/p1/transfer') { posts += 1; await route.fulfill({ json: { results: [{ status: 'created' }] } }); return true; }
    if (path === '/api/admin/stripe-batches') { await route.fulfill({ json: [] }); return true; }
    if (path === '/api/admin/stripe-accounts') { await route.fulfill({ json: { configured: false, items: [] } }); return true; }
    if (path.startsWith('/api/admin/owner-payouts')) { await route.fulfill({ json: [] }); return true; }
    return false;
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/admin/repasses');
  await expect(page.getByText('R-TESTE')).toBeVisible();
  await expect(page.getByText('Pronta para transferir')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: 'test-results/card597-divisao-390.png', fullPage: true });
  await page.getByRole('button', { name: 'Transferir', exact: true }).click();
  expect(posts).toBe(0);                               // pede confirmação e motivo
  const confirm = page.getByRole('dialog').getByRole('button', { name: 'Confirmar transferência' });
  await expect(confirm).toBeDisabled();
  await page.getByRole('dialog').getByRole('textbox').fill('Repasse conferido');
  await confirm.click();
  await expect(page.getByText(/Transferido/).first()).toBeVisible();
  await expect(page.getByRole('button', { name: 'Transferir', exact: true })).toHaveCount(0);
  expect(posts).toBe(1);
});
