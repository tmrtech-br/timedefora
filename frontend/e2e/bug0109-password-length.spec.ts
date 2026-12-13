import { expect, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

// Never record password input in diagnostic artifacts.
test.use({ trace: 'off', screenshot: 'off', video: 'off' });

for (const route of ['/cadastrar', '/redefinir-senha?token=test']) {
  test(`BUG-0109 limites Unicode e confirmação ${route}`, async ({ page, context, browserName }) => {
    await installMockApi(page, { authenticated: false });
    await page.goto(route);
    const fields = page.locator('input[autocomplete="new-password"]');
    await expect(fields).toHaveCount(2);
    for (const character of ['x', '😀']) {
      for (const size of [64, 127, 128, 129]) {
        const value = 'Ab1!' + character.repeat(size - 4);
        for (const field of await fields.all()) {
          await field.fill(value);
          expect(await field.evaluate((el: HTMLInputElement) => Array.from(el.value).length)).toBe(size);
          expect(await field.getAttribute('aria-invalid')).toBe(size > 128 ? 'true' : 'false');
        }
      }
    }
    const first = fields.first();
    await first.fill('Ab1!' + 'x'.repeat(124));
    await first.press('End');
    await first.pressSequentially('x');
    await expect(first).toHaveAttribute('aria-invalid', 'true');
    await expect(page.getByText('A senha deve ter no máximo 128 caracteres.', { exact: true }).first()).toBeVisible();
    await first.press('Backspace');
    await expect(first).toHaveAttribute('aria-invalid', 'false');
    if (browserName === 'chromium') {
      await context.grantPermissions(['clipboard-read', 'clipboard-write']);
      for (const size of [128, 129]) {
        await first.fill('');
        await page.evaluate((n) => navigator.clipboard.writeText('Ab1!' + '😀'.repeat(n - 4)), size);
        await first.focus();
        await first.press('Control+V');
        expect(await first.evaluate((el: HTMLInputElement) => Array.from(el.value).length)).toBe(size);
        await expect(first).toHaveAttribute('aria-invalid', size > 128 ? 'true' : 'false');
      }
    }
  });
}

test('BUG-0109 login e alteração bloqueiam excesso antes de enviar', async ({ page }) => {
  let sent = 0;
  await installMockApi(page, { authenticated: false }, ({ path, method }) => {
    if (method === 'POST' && path === '/api/auth/login') sent++;
    return false;
  });
  await page.goto('/entrar');
  await page.locator('input[autocomplete="email"]').fill('test@example.test');
  await page.locator('input[autocomplete="current-password"]').fill('Ab1!' + '😀'.repeat(125));
  await expect(page.getByRole('button', { name: 'Entrar', exact: true })).toBeDisabled();
  await page.locator('form').evaluate((form: HTMLFormElement) => form.requestSubmit());
  expect(sent).toBe(0);

  await installMockApi(page, makeUserSession(), async ({ route, path, method }) => {
    if (path === '/api/me/stats') {
      await route.fulfill({ json: { minutes_played: 0, sessions: 0, total_spent_cents: 0, favorites: 0, top_games: [] } });
      return true;
    }
    if (method === 'POST' && path === '/api/me/password') sent++;
    return false;
  });
  await page.goto('/perfil');
  await page.getByRole('button', { name: 'Alterar senha', exact: true }).click();
  const dialog = page.getByRole('dialog');
  const current = dialog.locator('input[autocomplete="current-password"]');
  const newPassword = dialog.locator('input[autocomplete="new-password"]').first();
  const confirm = dialog.locator('input[autocomplete="new-password"]').last();
  await current.fill('Ab1!' + '😀'.repeat(125));
  await newPassword.fill('Cd2!' + '😀'.repeat(124));
  await confirm.fill('Cd2!' + '😀'.repeat(124));
  await expect(dialog.getByRole('button', { name: 'Alterar senha', exact: true })).toBeDisabled();
  await dialog.locator('form').evaluate((form: HTMLFormElement) => form.requestSubmit());
  expect(sent).toBe(0);
  await current.fill('ValidCurrent123!');
  await expect(dialog.getByRole('button', { name: 'Alterar senha', exact: true })).toBeEnabled();
  await confirm.pressSequentially('x');
  await expect(dialog.getByRole('button', { name: 'Alterar senha', exact: true })).toBeDisabled();
  expect(await confirm.getAttribute('aria-invalid')).toBe('true');
});
