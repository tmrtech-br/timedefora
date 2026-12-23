import { expect, test } from '@playwright/test';

const json = (body: unknown) => ({ contentType: 'application/json', body: JSON.stringify(body) });

test('quem veio de um jogo leva o destino do cadastro para o login', async ({ page }) => {
  await page.route('**/api/**', (route) => route.fulfill(json({})));
  await page.route('**/api/maintenance', (route) => route.fulfill(json({ state: 'off' })));
  await page.route('**/api/me/session', (route) => route.fulfill(json({ authenticated: false, user: null })));
  await page.goto('/cadastrar?proximo=%2Fjogos%2Fastro-bot');
  await expect(page.locator('form').getByRole('link', { name: 'Entrar' })).toHaveAttribute('href', '/entrar?proximo=%2Fjogos%2Fastro-bot');
  await page.goto('/cadastrar?proximo=%2F%2Fexemplo.invalid');
  await expect(page.locator('form').getByRole('link', { name: 'Entrar' })).toHaveAttribute('href', '/entrar?proximo=%2F');
});
