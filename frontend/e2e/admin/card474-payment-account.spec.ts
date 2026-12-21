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
  const heading = page.getByRole('button', { name: /Conta de pagamentos e recebimentos/ });
  await expect(heading).toHaveAttribute('aria-expanded', 'false');
  await expect(page.getByText('Loja Exemplo')).toBeHidden();
  const filters = page.getByRole('region', { name: 'Filtrar parâmetros' });
  expect((await filters.boundingBox())!.y).toBeLessThan((await heading.boundingBox())!.y);
  await heading.click();
  await expect(heading).toHaveAttribute('aria-expanded', 'true');
  await expect(page.getByText('Loja Exemplo')).toBeVisible();
  await expect(page.getByText(/não é cadastrada neste sistema/i)).toBeVisible();
  await page.getByRole('button', { name: 'Recolher tudo' }).click();
  await expect(heading).toHaveAttribute('aria-expanded', 'false');
  await page.getByRole('button', { name: 'Expandir tudo' }).click();
  await expect(heading).toHaveAttribute('aria-expanded', 'true');
  await page.reload();
  await expect(heading).toHaveAttribute('aria-expanded', 'true');
  await page.getByRole('button', { name: 'Recolher tudo' }).click();
  await page.getByPlaceholder('Nome ou descrição').fill('conta de pagamentos');
  await expect(heading).toHaveAttribute('aria-expanded', 'true');
  await page.getByRole('button', { name: 'Recolher tudo' }).click();
  await expect(heading).toHaveAttribute('aria-expanded', 'false');
  await page.getByRole('button', { name: 'Expandir tudo' }).click();
  await expect(heading).toHaveAttribute('aria-expanded', 'true');
  await page.getByRole('button', { name: 'Limpar filtros' }).click();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('recolher uma seção após Expandir tudo mantém as outras abertas, inclusive após recarregar', async ({ page }) => {
  assertNotProduction('card474');
  await installMockApi(page, makeUserSession(['admin']), ({ route, path }) => {
    if (path === '/api/admin/settings') { route.fulfill({ json: { values: {}, defaults: {}, critical: [] } }); return true; }
    if (path === '/api/admin/platforms' || path === '/api/admin/consoles') { route.fulfill({ json: [] }); return true; }
    if (path === '/api/admin/settings/payment-account') { route.fulfill({ json: { account: null, provider: 'mercadopago', environment: 'test', token_configured: false, webhook_secret_configured: false, webhook_url: 'https://api.exemplo.com/webhooks/mercadopago', last_webhook: null, payments_live: false } }); return true; }
    return false;
  });
  await page.goto('/admin/parametros');
  const heads = page.locator('.params-section-head');
  const open = page.locator('.params-section-head[aria-expanded="true"]');
  const features = page.getByRole('button', { name: /^Funções/ });
  await page.getByRole('button', { name: 'Expandir tudo' }).click();
  const total = await heads.count();
  expect(total).toBeGreaterThan(2);
  await expect(open).toHaveCount(total);

  await features.click();
  await expect(features).toHaveAttribute('aria-expanded', 'false');
  await expect(open).toHaveCount(total - 1);
  await page.reload();
  await expect(features).toHaveAttribute('aria-expanded', 'false');
  await expect(open).toHaveCount(total - 1);

  // Abrir uma seção recolhida continua no modo acordeão.
  await features.click();
  await expect(features).toHaveAttribute('aria-expanded', 'true');
  await expect(open).toHaveCount(1);
});
