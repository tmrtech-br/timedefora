import { expect, test } from '@playwright/test';

async function mockUnverifiedUser(page: import('@playwright/test').Page) {
  await page.route('**/api/auth/me', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        id: 'user-1',
        email: 'teste@example.com',
        username: 'teste',
        full_name: 'Teste',
        roles: ['client'],
        email_verified: false,
        mfa_enabled: false,
        mfa_verified: false,
        has_password: true,
        unread_notifications: 0,
        created_at: '2026-01-01T00:00:00Z',
      }),
    }),
  );
  await page.route('**/api/features', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({}),
    }),
  );
}

test.describe('DigitCodeField', () => {
  test('digitar sequencial, apagar no meio, colar 6 digitos e colar invalido', async ({ page }) => {
    await mockUnverifiedUser(page);
    await page.goto('/verificar-email');

    const boxes = page.locator('[role="group"] input[inputmode="numeric"]');
    await expect(boxes).toHaveCount(6);
    await expect(boxes.nth(0)).toHaveAttribute('autocomplete', 'one-time-code');

    // 1. Digitar sequencial com avanco automatico
    await boxes.nth(0).focus();
    await page.keyboard.type('481516');
    for (let i = 0; i < 6; i++) {
      await expect(boxes.nth(i)).toHaveValue('481516'[i]);
    }
    const submitBtn = page.getByRole('button', { name: 'Confirmar' });
    await expect(submitBtn).toBeEnabled();

    // 2. Apagar no meio (caixa 3 = index 2)
    await boxes.nth(2).focus();
    await page.keyboard.press('Backspace');
    await expect(boxes.nth(2)).toHaveValue('');
    await expect(boxes.nth(3)).toHaveValue('5');
    await expect(submitBtn).toBeDisabled();

    // Redigitar na caixa 3 e verificar que completa
    await page.keyboard.type('9');
    await expect(boxes.nth(2)).toHaveValue('9');
    await expect(submitBtn).toBeEnabled();

    // 3. Colar 6 digitos com espacos e tracos
    await boxes.nth(0).evaluate((el) => {
      const dt = new DataTransfer();
      dt.setData('text/plain', ' 12-34 56 ');
      el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
    });
    for (let i = 0; i < 6; i++) {
      await expect(boxes.nth(i)).toHaveValue('123456'[i]);
    }

    // 4. Colar invalido preserva valor atual e exibe erro
    await boxes.nth(0).evaluate((el) => {
      const dt = new DataTransfer();
      dt.setData('text/plain', 'abc---');
      el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
    });
    await expect(page.getByRole('alert')).toContainText('Não encontrei dígitos');
    await expect(boxes.nth(0)).toHaveValue('1');
  });

  test('layout responsivo 320px-430px sem rolagem lateral', async ({ page }) => {
    await mockUnverifiedUser(page);
    await page.setViewportSize({ width: 320, height: 640 });
    await page.goto('/verificar-email');
    await expect(page.locator('[role="group"] input[inputmode="numeric"]')).toHaveCount(6);
    const overflow320 = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    expect(overflow320).toBe(false);

    await page.setViewportSize({ width: 430, height: 800 });
    const overflow430 = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    expect(overflow430).toBe(false);
  });
});
