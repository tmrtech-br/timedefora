import { expect, test } from '@playwright/test';

const json = (body: unknown) => ({ contentType: 'application/json', body: JSON.stringify(body) });

test('home mostra título e texto antes das respostas do servidor', async ({ page }) => {
  await page.route('**/api/**', () => { /* sem resposta: simula servidor lento */ });
  await page.goto('/');
  await expect(page.getByRole('heading', { level: 1, name: 'timedefora' })).toBeVisible();
  await expect(page.getByText('Sua locadora de games na nuvem.')).toBeVisible();
});

test('capas dos cartões usam imagem adiada', async ({ page }) => {
  const game = { id: 'g1', slug: 'jogo', title: 'Jogo QA', cover_url: '/logo.png', banner_url: null, short_description: '', platforms: [], genres: [],
    release_date: null, is_demo: false, status: 'available', status_label: 'Disponível', queue_size: 0, estimated_wait_minutes: null,
    owner_label: null, rating: null, rating_count: null, coming_soon: false, starting_price_cents: 100 };
  await page.route('**/api/**', (route) => route.fulfill(json({})));
  await page.route('**/api/maintenance', (route) => route.fulfill(json({ state: 'off' })));
  await page.route('**/api/me/session', (route) => route.fulfill(json({ authenticated: false, user: null })));
  await page.route('**/api/catalog/home', (route) => route.fulfill(json({ demo_mode: false, sales_paused: false, featured: null, featured_games: [game], sections: {}, live_queue: null })));
  await page.goto('/');
  const cover = page.locator('.game-card .game-art-img').first();
  await expect(cover).toHaveAttribute('loading', 'lazy');
  await expect(cover).toBeVisible();
});
