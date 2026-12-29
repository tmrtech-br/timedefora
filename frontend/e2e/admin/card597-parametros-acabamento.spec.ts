import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';

async function open(page: Page, values: Record<string, unknown>) {
  assertNotProduction('card597');
  await installMockApi(page, makeUserSession(['superadmin']), ({ route, path }) => {
    if (path === '/api/admin/settings') { route.fulfill({ json: { values, defaults: {}, critical: [] } }); return true; }
    if (path === '/api/admin/platforms' || path === '/api/admin/consoles') { route.fulfill({ json: [] }); return true; }
    if (path === '/api/admin/settings/stripe-status') { route.fulfill({ json: { secret_key: true, webhook_secret: true, test_users: ['dono_teste'], webhook_lookup: 'missing', webhook_id: null } }); return true; }
    if (path === '/api/admin/settings/payment-account') { route.fulfill({ json: { account: null, provider: 'mercadopago', environment: 'test', token_configured: false, webhook_secret_configured: false, webhook_url: 'https://api.exemplo.com/webhooks/mercadopago', last_webhook: null, payments_live: false } }); return true; }
    return false;
  });
  await page.goto('/admin/parametros');
  await page.getByRole('button', { name: /^Pagamentos e recebimentos/ }).click();
}

const values = { payment_gateway: 'stripe', stripe_required_to_publish: false, stripe_payout_weekday: 0, stripe_payout_hour: 10 };

for (const [name, width, height] of [['desktop', 1280, 900], ['mobile', 390, 844]] as const) {
  test(`repasse semanal e exigir Stripe seguem o padrão da tela (${name})`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await open(page, values);
    const filter = page.getByRole('region', { name: 'Filtrar parâmetros' }).getByRole('combobox', { name: 'Tipo' });
    const look = (el: Element) => { const s = getComputedStyle(el); return [s.height, s.borderTopWidth, s.borderTopColor, s.borderTopLeftRadius, s.paddingLeft, s.fontSize]; };
    const expected = await filter.evaluate(look);
    for (const label of ['Dia', 'Hora']) expect(await page.getByRole('combobox', { name: label }).evaluate(look)).toEqual(expected);

    const toggle = page.getByRole('switch', { name: 'Exigir cadastro Stripe: desligado' });
    await expect(toggle).toHaveAttribute('aria-checked', 'false');
    await expect(page.getByRole('checkbox')).toHaveCount(0);
    await toggle.click();                                       // pede confirmação antes de salvar
    await expect(page.getByRole('dialog')).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  });
}
