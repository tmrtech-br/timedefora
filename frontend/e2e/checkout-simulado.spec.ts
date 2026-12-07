import { expect, test, type Page } from '@playwright/test';

const PAYMENT_ID = 'pay-mel-0110';
const USER = {
  id: 'user-mel-0110', full_name: 'Jogador Teste', username: 'jogador_teste', email: 'jogador@example.com', status: 'active', avatar_url: null,
  email_verified: true, roles: ['player'], mfa_enabled: false, mfa_verified: false, has_password: true, unread_notifications: 0,
  marketing_opt_in: false, created_at: '2026-01-01T00:00:00.000Z',
};

async function mock(page: Page, method: 'pix' | 'card') {
  await page.route('**/api/me/session', (route) => route.fulfill({ json: { authenticated: true, user: USER } }));
  await page.route(`**/api/payments/${PAYMENT_ID}`, (route) => route.fulfill({ json: {
    id: PAYMENT_ID, status: 'pending', method, amount_cents: 2500, reservation_id: 'res-1', code: 'LP-0110', title: 'God of War Ragnarök', simulated: true,
  } }));
}

for (const viewport of [{ width: 1280, height: 800 }, { width: 390, height: 844 }]) {
  test.describe(`checkout simulado ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport });

    test('Pix: QR, chave copia e cola marcada como simulada, copiar com confirmação, sem rolagem lateral', async ({ page, context }) => {
      await context.grantPermissions(['clipboard-read', 'clipboard-write']);
      await mock(page, 'pix');
      await page.goto(`/checkout/simulado/${PAYMENT_ID}`);
      await expect(page.getByText('Código de exemplo · simulado')).toBeVisible();
      await expect(page.getByRole('img', { name: 'QR code do Pix simulado' })).toBeVisible();
      const key = page.getByLabel('Pix copia e cola');
      await expect(key).toHaveValue(/SIMULADO/);
      await page.getByRole('button', { name: 'Copiar' }).click();
      await expect(page.getByRole('button', { name: 'Copiado' })).toBeVisible();
      expect(await page.evaluate(() => navigator.clipboard.readText())).toContain('SIMULADO');
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    });

    test('Enviar chave sem compartilhamento nativo copia como alternativa', async ({ page, context }) => {
      await context.grantPermissions(['clipboard-read', 'clipboard-write']);
      await page.addInitScript(() => { Object.defineProperty(navigator, 'share', { value: undefined, configurable: true }); });
      await mock(page, 'pix');
      await page.goto(`/checkout/simulado/${PAYMENT_ID}`);
      await page.getByRole('button', { name: 'Enviar chave' }).click();
      await expect(page.getByRole('button', { name: 'Copiado' })).toBeVisible();
    });

    test('Cartão não mostra a área do Pix', async ({ page }) => {
      await mock(page, 'card');
      await page.goto(`/checkout/simulado/${PAYMENT_ID}`);
      await expect(page.getByRole('button', { name: 'Simular pagamento aprovado' })).toBeVisible();
      await expect(page.getByLabel('Pix copia e cola')).toHaveCount(0);
    });
  });
}
