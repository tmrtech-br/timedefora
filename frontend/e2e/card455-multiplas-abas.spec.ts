import { expect, test } from '@playwright/test';

test('nova aba duplicada assume a mesma sessão e Jogar aqui devolve o controle', async ({ context, page }) => {
  let joins = 0;
  await context.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const now = Date.now();
    if (path.endsWith('/reservations/res455/join')) {
      joins++;
      return route.fulfill({ json: { session_id: 'sess455', input_token: `token-${joins}`, connection_id: `conn-${joins}` } });
    }
    const json = path.endsWith('/me/session') ? { authenticated: true, user: { id: 'u1', roles: ['user'] } }
      : path.endsWith('/maintenance') ? { state: 'off' }
      : path.endsWith('/sessions/sess455') ? { id: 'sess455', status: 'active', game: 'Jogo', console: 'PS5',
        reservation_id: 'res455', input_device: 'gamepad', simulated: true, remaining_seconds: 3600,
        connection_id: joins ? `conn-${joins}` : null, server_time: new Date(now).toISOString(),
        contract_ends_at: new Date(now + 3600000).toISOString(), metrics: null }
      : [];
    return route.fulfill({ json });
  });
  await page.goto('/jogar/sess455');
  await expect.poll(() => joins).toBe(1);
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem('lp_conn_sess455'))).toBe('conn-1');
  const popupPromise = page.waitForEvent('popup');
  await page.evaluate(() => window.open('/jogar/sess455', '_blank'));
  const second = await popupPromise;
  await expect.poll(() => joins).toBe(2);
  await expect(page.getByText('Esta sessão foi aberta em', { exact: false })).toBeVisible();
  await expect.poll(() => second.evaluate(() => sessionStorage.getItem('lp_conn_sess455'))).toBe('conn-2');
  const resumed = page.waitForEvent('load');
  await page.getByRole('button', { name: 'Jogar aqui' }).first().click();
  await resumed;
  await expect.poll(() => joins).toBe(3);
  await expect(second.getByText('Esta sessão foi aberta em', { exact: false })).toBeVisible();
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem('lp_conn_sess455'))).toBe('conn-3');
  const displacedCopyPromise = second.waitForEvent('popup');
  await second.evaluate(() => window.open('/jogar/sess455', '_blank'));
  const displacedCopy = await displacedCopyPromise;
  await expect(displacedCopy.getByText('Esta sessão foi aberta em', { exact: false })).toBeVisible();
  await displacedCopy.waitForTimeout(1200);
  expect(joins).toBe(3);
  await displacedCopy.close();
  await page.reload();
  await expect(page.getByText('Stream simulado')).toBeVisible();
  await page.waitForTimeout(800);
  expect(joins).toBe(3);
});

test('aba oculta consulta devagar e atualiza imediatamente ao voltar', async ({ page }) => {
  let connection = 'conn-old';
  let stateRequests = 0;
  await page.addInitScript(() => {
    sessionStorage.setItem('lp_input_sess-hidden', 'token-old');
    sessionStorage.setItem('lp_conn_sess-hidden', 'conn-old');
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
  });
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const now = Date.now();
    if (path.endsWith('/sessions/sess-hidden')) stateRequests++;
    const json = path.endsWith('/me/session') ? { authenticated: true, user: { id: 'u1', roles: ['user'] } }
      : path.endsWith('/maintenance') ? { state: 'off' }
      : path.endsWith('/sessions/sess-hidden') ? { id: 'sess-hidden', status: 'active', game: 'Jogo', console: 'PS5',
        reservation_id: 'res-hidden', input_device: 'gamepad', simulated: true, remaining_seconds: 3600,
        connection_id: connection, server_time: new Date(now).toISOString(),
        contract_ends_at: new Date(now + 3600000).toISOString(), metrics: null }
      : [];
    return route.fulfill({ json });
  });
  await page.goto('/jogar/sess-hidden');
  await expect(page.getByText('Stream simulado')).toBeVisible();
  const initialRequests = stateRequests;
  connection = 'conn-new';
  await page.waitForTimeout(6500);
  expect(stateRequests).toBe(initialRequests);
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
    document.dispatchEvent(new Event('visibilitychange'));
  });
  await expect(page.getByText('Esta sessão foi aberta em', { exact: false })).toBeVisible({ timeout: 3000 });
});
