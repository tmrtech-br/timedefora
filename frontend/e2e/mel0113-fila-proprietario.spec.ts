import { expect, test, type Page } from '@playwright/test';

function queue(n: number) {
  return Array.from({ length: n }, (_, i) => ({
    position: i + 1, status: i === 0 ? 'playing' : 'waiting', username: `jogador${i + 1}`, minutes: 30, is_me: false,
    estimated_start_at: '2026-12-07T18:00:00-03:00', estimated_end_at: '2026-12-07T18:30:00-03:00',
  }));
}

async function mockGame(page: Page, items: ReturnType<typeof queue>, owner: string | null) {
  await page.route('**/api/**', (route) => {
    const url = new URL(route.request().url());
    const reply = (json: unknown) => route.fulfill({ json });
    if (url.pathname === '/api/me/session') return reply({ authenticated: false });
    if (url.pathname === '/api/catalog/games/fila') return reply({
      id: 'game', slug: 'fila', title: 'Jogo da fila', status: 'available', status_label: 'Disponível', platforms: [], genres: [],
      rate_cents_per_minute: 100, min_minutes: 10, max_minutes: 120, packages: [],
      availability: { server_time: '2026-12-07T17:00:00-03:00', notice: '', consoles: [{
        console_id: 'console', console_name: 'PS5-01', owner_label: owner, messages: [], queue: items, queue_size: items.length, packages: [],
      }] },
    });
    return reply({});
  });
  await page.goto('/jogos/fila');
}

for (const viewport of [{ width: 1280, height: 800 }, { width: 390, height: 844 }]) {
  test.describe(`página do jogo ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport });

    test('fila vazia não mostra o botão Ver fila', async ({ page }) => {
      await mockGame(page, [], null);
      await expect(page.getByRole('heading', { name: 'Jogo da fila' })).toBeVisible();
      await expect(page.getByRole('button', { name: 'Ver fila' })).toHaveCount(0);
    });

    test('fila grande abre em mini tela, limita a lista, mostra mais e fecha com Esc', async ({ page }) => {
      await mockGame(page, queue(120), 'Maria P.');
      await expect(page.getByText('Proprietário: Maria P.').first()).toBeVisible();
      await page.getByRole('button', { name: 'Ver fila' }).click();
      const dialog = page.getByRole('dialog', { name: /Fila · PS5-01/ });
      await expect(dialog).toBeVisible();
      await expect(dialog.locator('.queue-row')).toHaveCount(50);
      await dialog.getByRole('button', { name: /Mostrar mais/ }).click();
      await expect(dialog.locator('.queue-row')).toHaveCount(100);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
      await page.keyboard.press('Escape');
      await expect(dialog).toBeHidden();
    });
  });
}
