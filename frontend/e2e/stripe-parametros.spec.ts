import { expect, test, type Page } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';

const me = { authenticated: true, user: { id: 'a', username: 'chefe', roles: ['superadmin'], mfa_enabled: true, mfa_verified: true, permission_overrides: {} } };

async function open(page: Page, gateway: string) {
  await installMockApi(page, me, async ({ route, path }) => {
    if (path === '/api/admin/settings') {
      await route.fulfill({ json: { values: { payment_gateway: gateway }, defaults: {}, critical: [], stripe: { configured: true, test_users: 1 } } });
      return true;
    }
    if (path === '/api/admin/settings/payment-account') { await route.fulfill({ status: 503, json: { code: 'x', message: 'bloco do Mercado Pago' } }); return true; }
    if (path === '/api/admin/settings/stripe-status') {
      await route.fulfill({ json: { secret_key: true, webhook_secret: false, test_users: ['dono_teste'], webhook_lookup: 'found', webhook_id: 'we_…abcd' } });
      return true;
    }
    if (path === '/api/admin/consoles') { await route.fulfill({ json: [] }); return true; }
    return false;
  });
  await page.goto('/admin/parametros');
  await page.getByRole('button', { name: /Pagamentos e recebimentos/ }).click();
}

test('Stripe ativo: mostra o Stripe e recolhe o Mercado Pago', async ({ page }) => {
  await open(page, 'stripe');
  await expect(page.getByText('dono_teste')).toBeVisible();
  await expect(page.getByText('we_…abcd')).toBeVisible();
  const toggle = page.getByRole('button', { name: /Mercado Pago \(inativo\)/ });
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await expect(page.getByText('bloco do Mercado Pago')).toHaveCount(0);
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: 'test-results/card597-parametros-390.png', fullPage: true });
});

test('Mercado Pago ativo: o inverso', async ({ page }) => {
  await open(page, 'mercadopago');
  await expect(page.getByRole('button', { name: /Stripe \(teste\) \(inativo\)/ })).toBeVisible();
  await expect(page.getByText('dono_teste')).toHaveCount(0);
});
