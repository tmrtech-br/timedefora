import { expect, test, type Locator } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

/** Card 506, nível 1 nas ações de conta. Em tela com várias ações, só o botão clicado gira. */
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const notes = [{ id: 'n1', title: 'Aviso', body: 'Texto', created_at: new Date().toISOString(), read_at: null, link: null, kind: 'info' }];

async function expectSpinning(button: Locator) {
  await expect(button).toHaveAttribute('aria-busy', 'true');
  await expect(button).toBeDisabled();
  await expect(button.locator('[data-spinner]')).toBeVisible();
}

test('notificações: só "Marcar todas como lidas" gira, e envia uma vez', async ({ page }) => {
  let posts = 0;
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (route.request().method() !== 'GET' && path.startsWith('/api/me/notifications')) {
      posts += 1;
      await sleep(2000);
      await route.fulfill({ json: {} });
      return true;
    }
    if (path.startsWith('/api/me/notifications')) { await route.fulfill({ json: notes }); return true; }
    return false;
  });
  await page.goto('/notificacoes');
  const read = page.locator('button', { hasText: 'Marcar todas como lidas' });
  const clear = page.locator('button', { hasText: 'Limpar notificações' });
  await read.click();
  await expectSpinning(read);
  await expect(clear).not.toHaveAttribute('aria-busy', 'true');
  await expect(clear.locator('[data-spinner]')).toHaveCount(0);
  await expect(read).not.toHaveAttribute('aria-busy', 'true', { timeout: 10_000 });
  expect(posts).toBe(1);
});

test('verificar e-mail: "Confirmar" gira até a resposta', async ({ page }) => {
  let posts = 0;
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/me/session') return route.fulfill({ json: { authenticated: true, user: {
      id: 'u', username: 'qa', email: 'qa@example.test', roles: ['client'], email_verified: false } } });
    if (route.request().method() === 'POST' && path.includes('verif')) {
      posts += 1;
      await sleep(2000);
      return route.fulfill({ status: 422, json: { detail: 'Código inválido.' } });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto('/verificar-email');
  await page.locator('input').first().fill('123456');
  const button = page.locator('form button.btn.primary.block');
  await button.click();
  await expectSpinning(button);
  await expect(page.getByText('Código inválido.')).toBeVisible({ timeout: 10_000 });
  expect(posts).toBe(1);
});
