import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';

const CAPTURES_DIR = process.env.CARD597_CAPTURES_DIR || 'test-results';
const capturePath = (name: string) => path.join(CAPTURES_DIR, name);

const me = { authenticated: true, user: { id: 'a', username: 'chefe', roles: ['superadmin'], mfa_enabled: true, mfa_verified: true, permission_overrides: {} } };

async function open(page: Page, gateway: string) {
  await installMockApi(page, me, async ({ route, path: api }) => {
    if (api === '/api/admin/settings') {
      await route.fulfill({ json: { values: { payment_gateway: gateway }, defaults: {}, critical: [], stripe: { configured: true, test_users: 1 } } });
      return true;
    }
    if (api === '/api/admin/settings/payment-account') { await route.fulfill({ status: 503, json: { code: 'x', message: 'bloco do Mercado Pago' } }); return true; }
    if (api === '/api/admin/settings/stripe-status') {
      await route.fulfill({ json: { secret_key: true, webhook_secret: false, test_users: ['dono_teste'], webhook_lookup: 'found', webhook_id: 'we_…abcd' } });
      return true;
    }
    if (api === '/api/admin/consoles') { await route.fulfill({ json: [] }); return true; }
    return false;
  });
  await page.goto('/admin/parametros');
  await page.getByRole('button', { name: /Pagamentos e recebimentos/ }).click();
}

test('Stripe ativo: mostra o Stripe, recolhe o Mercado Pago e alinha radios sem quebra nos 4 tamanhos', async ({ page }) => {
  await open(page, 'stripe');
  await expect(page.getByText('dono_teste')).toBeVisible();
  await expect(page.getByText('we_…abcd')).toBeVisible();
  const toggle = page.getByRole('button', { name: /Mercado Pago \(inativo\)/ });
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await expect(page.getByText('bloco do Mercado Pago')).toHaveCount(0);

  const mpOption = page.locator('.param-gateway-option', { hasText: 'Mercado Pago' });
  const stripeOption = page.locator('.param-gateway-option', { hasText: 'Stripe (somente teste)' });

  for (const [width, height] of [[1440, 900], [820, 1180], [844, 390], [390, 844]]) {
    await page.setViewportSize({ width, height });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

    const mpBox = await mpOption.boundingBox();
    const stripeBox = await stripeOption.boundingBox();
    expect(mpBox).not.toBeNull();
    expect(stripeBox).not.toBeNull();
    // Os dois radios permanecem na mesma linha, alinhados e sem quebra de linha no texto.
    expect(Math.abs(mpBox!.y - stripeBox!.y)).toBeLessThanOrEqual(2);
    expect(mpBox!.x + mpBox!.width).toBeLessThanOrEqual(stripeBox!.x + 1);
    const mpLines = await mpOption.locator('span').evaluate((el) => el.getClientRects().length);
    const stripeLines = await stripeOption.locator('span').evaluate((el) => el.getClientRects().length);
    expect(mpLines).toBe(1);
    expect(stripeLines).toBe(1);

    await page.screenshot({ path: capturePath(`parametros-${width}x${height}.png`), fullPage: true });
  }
});

test('Mercado Pago ativo: o inverso', async ({ page }) => {
  await open(page, 'mercadopago');
  await expect(page.getByRole('button', { name: /Stripe \(teste\) \(inativo\)/ })).toBeVisible();
  await expect(page.getByText('dono_teste')).toHaveCount(0);
});
