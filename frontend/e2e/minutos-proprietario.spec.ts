import { expect, test } from '@playwright/test';

// Console de proprietário cobra por minuto: aceita qualquer inteiro do intervalo, não só os pacotes da lista.
test('proprietário: informa 11 minutos entre os pacotes e libera a reserva', async ({ page }) => {
  await page.route('**/api/**', (route) => {
    const url = new URL(route.request().url());
    const reply = (json: unknown) => route.fulfill({ json });
    if (url.pathname === '/api/me/session') return reply({ authenticated: false });
    if (url.pathname === '/api/catalog/games/dono/quote') {
      return reply({ available: true, price_cents: Number(url.searchParams.get('minutes')) * 100 });
    }
    if (url.pathname === '/api/catalog/games/dono') return reply({
      id: 'game', title: 'Jogo do proprietário', status: 'available', status_label: 'Disponível', platforms: [], genres: [],
      rate_cents_per_minute: 0, min_minutes: 10, max_minutes: 120, packages: [],
      availability: { server_time: '2026-12-07T07:00:00-03:00', consoles: [{
        console_id: 'console', console_name: 'Console', messages: [], queue: [], queue_size: 0,
        queue_min_minutes: 10, queue_max_minutes: 54,
        packages: [10, 15].map((minutes) => ({ minutes, price_cents: minutes * 100, fits: true })),
      }] },
    });
    return reply({});
  });
  await page.goto('/jogos/dono');
  await page.getByRole('radio', { name: /Informar minutos/ }).check();
  const input = page.getByRole('spinbutton', { name: /Quantidade de minutos/ });
  await expect(input).toHaveAttribute('max', '54');
  const reserve = page.getByRole('button', { name: 'Entrar para reservar' });
  await input.fill('55');
  await expect(reserve).toBeDisabled();
  await input.fill('11');
  await expect(page.getByText('R$ 11,00', { exact: true })).toBeVisible();
  await expect(reserve).toBeEnabled();
});
