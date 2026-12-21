import { expect, test } from '@playwright/test';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';

test('conta de pagamentos apresenta dados fictícios sem corte no celular', async ({ page }) => {
  assertNotProduction('card474');
  await installMockApi(page, makeUserSession(['admin']), ({ route, path }) => {
    if (path === '/api/admin/settings') { route.fulfill({ json: { values: {}, defaults: {}, critical: [] } }); return true; }
    if (path === '/api/admin/platforms' || path === '/api/admin/consoles') { route.fulfill({ json: [] }); return true; }
    if (path === '/api/admin/settings/payment-account') { route.fulfill({ json: { account: { nickname: 'Loja Exemplo', email_masked: 'l•••@•••' }, provider: 'mercadopago', environment: 'test', token_configured: true, webhook_secret_configured: true, webhook_url: 'https://api.exemplo.com/webhooks/mercadopago', last_webhook: null, payments_live: false } }); return true; }
    return false;
  });
  await page.goto('/admin/parametros');
  const card = page.getByRole('region', { name: 'Conta de pagamentos e recebimentos' });
  await expect(card.getByText('Loja Exemplo')).toBeVisible();
  await expect(card.getByText(/não é cadastrada neste sistema/i)).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: 'E:/LocadoraOnline/relatorios/card474/celular.png', fullPage: true });
  await page.setViewportSize({ width: 1920, height: 1080 });
  await page.screenshot({ path: 'E:/LocadoraOnline/relatorios/card474/desktop.png' });
});
