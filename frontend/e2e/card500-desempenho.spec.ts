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
  await page.route('**/api/catalog/home**', (route) => route.fulfill(json({ demo_mode: false, sales_paused: false, featured: null, featured_games: [game], sections: {}, live_queue: null })));
  await page.goto('/');
  const cover = page.locator('.game-card .game-art-img').first();
  await expect(cover).toHaveAttribute('loading', 'lazy');
  await expect(cover).toBeVisible();
});

for (const [width, height] of [[390, 844], [820, 1180], [1440, 900]]) {
  test(`${width}px: o título não muda de lugar entre a checagem, o carregamento e os dados`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    const gate = Promise.withResolvers<void>();
    const data = Promise.withResolvers<void>();
    const game = { id: 'g1', slug: 'jogo', title: 'Jogo QA', cover_url: null, banner_url: null, short_description: 'Descrição', platforms: [], genres: [],
      release_date: null, is_demo: false, status: 'available', status_label: 'Disponível', queue_size: 0, estimated_wait_minutes: null,
      owner_label: null, rating: null, rating_count: null, coming_soon: false, starting_price_cents: 100 };
    await page.route('**/api/**', (route) => route.fulfill(json({})));
    await page.route('**/api/me/session', (route) => route.fulfill(json({ authenticated: false, user: null })));
    await page.route('**/api/maintenance', async (route) => { await gate.promise; await route.fulfill(json({ state: 'off' })); });
    await page.route('**/api/catalog/home**', async (route) => {
      await data.promise;
      await route.fulfill(json({ demo_mode: false, sales_paused: false, featured: { ...game, packages: [{ minutes: 30, price_cents: 100 }], console: null }, featured_games: [game], sections: {}, live_queue: null }));
    });
    await page.goto('/');
    const title = page.getByRole('heading', { level: 1, name: 'timedefora' });
    await expect(title).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    const position = async () => { const box = (await title.boundingBox())!; return [Math.round(box.x), Math.round(box.y)]; };
    const atGate = await position();
    gate.resolve();
    await expect(page.locator('nav[aria-label="Navegação principal"]')).toBeAttached();
    expect(await position()).toEqual(atGate);
    data.resolve();
    await expect(page.getByRole('link', { name: 'Jogar agora: Jogo QA' })).toBeVisible();
    expect(await position()).toEqual(atGate);
  });
}

test('a home junta a parte pública (CDN) com a fila ao vivo, buscada à parte', async ({ page }) => {
  const asked = new Set<string>();
  const live = { game_title: 'Jogo QA', game_slug: 'jogo', cover_url: null, console_name: 'PS5', playing: 'fulano', next: null,
    my_position: null, estimated_wait_minutes: 5, size: 1 };
  const queue = Promise.withResolvers<void>();
  await page.route('**/api/**', (route) => route.fulfill(json({})));
  await page.route('**/api/maintenance', (route) => route.fulfill(json({ state: 'off' })));
  await page.route('**/api/me/session', (route) => route.fulfill(json({ authenticated: false, user: null })));
  await page.route('**/api/catalog/home?**', async (route) => {
    const part = new URL(route.request().url()).searchParams.get('part')!;
    asked.add(part);
    if (part === 'public') return route.fulfill(json({ demo_mode: false, sales_paused: false, featured: null, featured_games: [], sections: {} }));
    await queue.promise;
    await route.fulfill(json({ live_queue: live }));
  });
  await page.goto('/');
  const panel = page.locator('.live-panel');
  await expect(panel).toContainText('Carregando');  // a página não espera a fila, nem a dá como vazia
  queue.resolve();
  await expect(panel).toContainText('Jogando agora: fulano');
  expect([...asked].sort()).toEqual(['live', 'public']);
});
