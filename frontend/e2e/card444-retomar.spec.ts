import { expect, test } from '@playwright/test';

test('entrada automática recusada oferece retomada por ação do jogador', async ({ page }) => {
  let joins = 0;
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    const now = Date.now();
    if (path.endsWith('/reservations/res1/join')) {
      joins++;
      return route.fulfill({ status: 403, json: { code: 'forbidden', message: 'Negado' } });
    }
    const json = path.endsWith('/me/session') ? { authenticated: true, user: { id: 'u1', roles: ['user'] } }
      : path.endsWith('/maintenance') ? { state: 'off' }
      : path.endsWith('/sessions/sess1') ? { id: 'sess1', status: 'active', game: 'Jogo', console: 'PS5',
        reservation_id: 'res1', input_device: 'gamepad', simulated: false, remaining_seconds: 3600,
        server_time: new Date(now).toISOString(), contract_ends_at: new Date(now + 3600000).toISOString(), metrics: null }
      : [];
    return route.fulfill({ json });
  });
  await page.goto('/jogar/sess1');
  const button = page.getByRole('button', { name: 'Jogar aqui' });
  await expect.poll(() => joins).toBe(1);
  await expect(page.getByText('Não foi possível abrir o jogo nesta tela.', { exact: false })).toBeVisible();
  await button.click();
  await expect.poll(() => joins).toBe(2);
  await expect(button).toBeEnabled();
});
