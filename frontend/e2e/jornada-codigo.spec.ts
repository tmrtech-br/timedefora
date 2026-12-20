import { expect, test } from '@playwright/test';
import { fillVerificationCode } from './helpers';

test('jornada preenche os seis dígitos e substitui o código incorreto', async ({ page }) => {
  const submitted: string[] = [];
  let verified = false;
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: {
      id: 'jogador', username: 'jogador', email: 'jogador@example.com', roles: ['client'],
      email_verified: verified, mfa_enabled: false, mfa_verified: false,
    } } });
    if (path === '/api/auth/verify-email') {
      const code = route.request().postDataJSON().code as string;
      submitted.push(code);
      if (code === '000000') return route.fulfill({ status: 400, json: { detail: 'Código incorreto' } });
      verified = true;
      return route.fulfill({ json: { ok: true } });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto('/verificar-email');
  await fillVerificationCode(page, '000000');
  await page.getByRole('button', { name: 'Confirmar' }).click();
  await expect(page.getByRole('alert').filter({ hasText: 'Código incorreto' })).toBeVisible();
  await fillVerificationCode(page, '123456');
  await page.getByRole('button', { name: 'Confirmar' }).click();
  await expect(page.getByText('E-mail confirmado')).toBeVisible();
  expect(submitted).toEqual(['000000', '123456']);
});
