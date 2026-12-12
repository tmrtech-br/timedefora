import { expect, test } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';

test.describe('[MEL-0128] Criar conta em seções @responsividade', () => {
  for (const [name, width, height] of [['desktop', 1440, 900], ['tablet', 820, 1180], ['celular', 390, 844]] as const) {
    test(`seções, termos e sem rolagem lateral em ${name}`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await installMockApi(page);
      await page.goto('/cadastrar', { waitUntil: 'domcontentloaded' });
      await expect(page.getByRole('heading', { level: 1, name: 'Criar conta' })).toBeVisible({ timeout: 15_000 });
      for (const h of ['Dados pessoais', 'Segurança da conta', 'Termos obrigatórios', 'Preferências opcionais']) {
        await expect(page.getByRole('heading', { level: 2, name: h })).toBeVisible();
      }
      await expect(page.getByText('Apenas o nome de usuário público é exibido nas filas públicas.')).toBeVisible();
      await expect(page.getByRole('link', { name: 'política de cancelamento e reembolso' })).toBeVisible();
      await expect(page.getByText('Aguardando senha')).toBeVisible();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(overflow).toBeLessThanOrEqual(0);
      const [a, b] = await Promise.all([page.getByRole('heading', { name: 'Dados pessoais' }).boundingBox(), page.getByRole('heading', { name: 'Segurança da conta' }).boundingBox()]);
      if (width > 860) expect(Math.abs(a!.y - b!.y)).toBeLessThan(4); else expect(b!.y).toBeGreaterThan(a!.y + 100);
    });
  }
});
