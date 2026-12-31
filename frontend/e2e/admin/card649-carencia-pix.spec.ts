import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from '../fixtures/mockApi';
import { assertNotProduction } from '../helpers/env';

const LABEL = 'Carência do Pix após ativar o MFA (horas)';
const KEY = 'streamer_pix_mfa_cooldown_hours';
const captures = process.env.CARD649_CAPTURES_DIR;

async function open(page: Page, role: 'superadmin' | 'admin') {
  assertNotProduction('card649');
  const saved: unknown[] = [];
  const values: Record<string, unknown> = { [KEY]: 24 };
  await installMockApi(page, makeUserSession([role]), async ({ route, path: api, method }) => {
    if (api === '/api/admin/settings') { await route.fulfill({ json: { values, defaults: { [KEY]: 24 }, critical: [KEY] } }); return true; }
    if (api === `/api/admin/settings/${KEY}` && method === 'PUT') {
      const body = route.request().postDataJSON();
      saved.push(body);
      values[KEY] = body.value;
      await route.fulfill({ json: { ok: true } });
      return true;
    }
    if (api === '/api/admin/platforms' || api === '/api/admin/consoles') { await route.fulfill({ json: [] }); return true; }
    if (api === '/api/admin/settings/payment-account') { await route.fulfill({ json: { account: null, provider: 'mercadopago', environment: 'test', token_configured: false, webhook_secret_configured: false, webhook_url: 'https://api.exemplo.com/webhooks/mercadopago', last_webhook: null, payments_live: false } }); return true; }
    return false;
  });
  await page.goto('/admin/parametros');
  await page.getByRole('button', { name: /^Pagamentos e recebimentos/ }).click();
  return saved;
}

for (const [width, height] of [[1440, 900], [390, 844]] as const) {
  test(`superadmin altera a carência do Pix (${width}px)`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const saved = await open(page, 'superadmin');
    const input = page.getByRole('spinbutton', { name: LABEL });
    const card = page.locator('fieldset', { has: input });
    await expect(input).toHaveValue('24');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    if (captures) {
      await card.scrollIntoViewIfNeeded();
      await page.screenshot({ path: path.join(captures, `card649-tela-${width}.png`) });
      await card.screenshot({ path: path.join(captures, `card649-campo-${width}.png`) });
    }

    await input.fill('721');
    await input.blur();
    await expect(card.getByRole('alert')).toHaveText('Informe um número inteiro de 1 a 720 horas.');
    await expect(input).toHaveValue('24');

    // Cancelar a confirmação devolve o valor salvo ao campo.
    await input.fill('12');
    await input.blur();
    await page.getByRole('dialog').getByRole('button', { name: 'Cancelar' }).click();
    await expect(input).toHaveValue('24');
    expect(saved).toEqual([]);

    await input.fill('48');
    await input.blur();
    await page.getByRole('dialog').getByRole('button', { name: 'Confirmar' }).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(input).toHaveValue('48');
    expect(saved).toEqual([{ value: 48, reason: '' }]);
  });
}

test('administrador comum não vê o campo', async ({ page }) => {
  await open(page, 'admin');
  await expect(page.getByRole('heading', { name: /Prazo dos repasses/ })).toBeVisible();
  await expect(page.getByRole('spinbutton', { name: LABEL })).toHaveCount(0);
});
