import { expect, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';

test('home: espera com fundo neutro, sem a imagem do controle, e banner com prioridade', async ({ page }) => {
  const data = Promise.withResolvers<void>();
  const controller: string[] = [];
  page.on('request', (request) => { if (request.url().includes('locaplay-studio')) controller.push(request.url()); });
  const card = { id: 'g1', slug: 'jogo', title: 'Jogo QA', cover_url: null, banner_url: '/logo.png', short_description: 'Descrição', platforms: [], genres: [],
    release_date: null, is_demo: false, status: 'available', status_label: 'Disponível', queue_size: 0, estimated_wait_minutes: null,
    owner_label: null, rating: null, rating_count: null, coming_soon: false, starting_price_cents: 100 };
  const others = [2, 3, 4].map((n) => ({ ...card, id: `g${n}`, slug: `jogo-${n}`, title: `Jogo ${n}` }));
  await installMockApi(page, makeUserSession(), async ({ route, path }) => {
    if (path === '/api/maintenance') { await route.fulfill({ json: { state: 'off' } }); return true; }
    if (path !== '/api/catalog/home') return false;
    await data.promise;
    await route.fulfill({ json: { demo_mode: false, sales_paused: false, featured: { ...card, packages: [], console: null }, featured_games: [card, ...others], sections: {}, live_queue: null } });
    return true;
  });
  await page.goto('/');
  const waiting = page.locator('.home-loading .hero-art');
  await expect(page.locator('nav[aria-label="Navegação principal"]')).toBeAttached();
  await expect(waiting).toHaveCSS('background-image', /^linear-gradient/);
  await expect(page.locator('link[rel="preconnect"][href="https://images.igdb.com"]')).toHaveCount(1);
  const height = async () => Math.round((await page.locator('.hero').boundingBox())!.height);
  const before = await height();
  data.resolve();
  await expect(page.locator('.hero-slide.on .hero-art-img')).toHaveAttribute('fetchpriority', 'high');
  expect(await height()).toBe(before);
  await page.waitForLoadState('networkidle');
  expect(controller).toEqual([]);
});
