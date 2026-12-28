import { expect, test } from '@playwright/test';
import { installMockApi } from './fixtures/mockApi';
import { assertNotProduction } from './helpers/env';

// Card 564: entrada fria da home em paralelo com /maintenance, sem duplicar pedido nem cachear dado velho.
test.beforeEach(() => assertNotProduction('card-564-entrada-fria'));

const sampleGame = {
  id: 'g-564',
  slug: 'gta-vi',
  title: 'GTA VI',
  short_description: 'Teste entrada fria.',
  cover_url: '/catalogo/gta-vi-capa.webp',
  banner_url: '/catalogo/gta-vi-banner.webp',
  platforms: [{ code: 'ps5', name: 'PS5', family: 'playstation' }],
  genres: ['Ação'],
  status: 'available',
  status_label: 'Disponível',
  queue_size: 0,
  estimated_wait_minutes: 0,
  starting_price_cents: 1200,
  price_per_minute_cents: 40,
  rating: 4.9,
  rating_count: 10,
  owner_label: 'Locadora Teste',
  coming_soon: false,
};

test('home inicia /catalog/home?part=public sem duplicar e sem cachear preço ao recarregar', async ({ page }) => {
  let publicCalls = 0;
  let maintenanceDone = false;
  let publicRequestedBeforeMaintenanceDone = false;
  let releaseMaintenance: (() => void) | null = null;
  const maintenanceGate = new Promise<void>((resolve) => {
    releaseMaintenance = resolve;
  });

  await installMockApi(page, { authenticated: false }, async ({ route, path, url }) => {
    if (path === '/api/maintenance') {
      if (!maintenanceDone) {
        await maintenanceGate;
        maintenanceDone = true;
      }
      await route.fulfill({ json: { state: 'off' } });
      return true;
    }
    if (path === '/api/catalog/home' && url.searchParams.get('part') === 'public') {
      publicCalls += 1;
      if (publicCalls === 1) {
        publicRequestedBeforeMaintenanceDone = !maintenanceDone;
        releaseMaintenance?.();
      }
      const priceCents = publicCalls === 1 ? 1200 : 1900;
      await route.fulfill({
        json: {
          demo_mode: false,
          sales_paused: false,
          featured: {
            ...sampleGame,
            packages: [{ minutes: 30, price_cents: priceCents }],
            console: { name: 'PS5-01', available: true, status_label: 'disponível' },
          },
          featured_games: [sampleGame],
          sections: { available_now: [sampleGame] },
        },
      });
      return true;
    }
    if (path === '/api/catalog/home' && url.searchParams.get('part') === 'live') {
      await route.fulfill({ json: { live_queue: null } });
      return true;
    }
    return false;
  });

  await page.goto('/');
  await expect(page.getByText('30 min — R$ 12')).toBeVisible();
  expect(publicRequestedBeforeMaintenanceDone).toBe(true);
  expect(publicCalls).toBe(1);

  // Recarregar a página sempre busca preço novo (sem cache velho).
  await page.reload();
  await expect(page.getByText('30 min — R$ 19')).toBeVisible();
  expect(publicCalls).toBe(2);
});

test('manutenção ativa continua bloqueando a home sem montar navegação', async ({ page }) => {
  await installMockApi(page, { authenticated: false }, async ({ route, path }) => {
    if (path === '/api/maintenance') {
      await route.fulfill({ json: { state: 'active', message: 'Manutenção programada de teste.' } });
      return true;
    }
    if (path === '/api/catalog/home') {
      await route.fulfill({ status: 503, json: { code: 'maintenance', detail: 'Manutenção programada de teste.' } });
      return true;
    }
    return false;
  });

  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Sistema em manutenção' })).toBeVisible();
  await expect(page.locator('nav[aria-label="Navegação principal"]')).toHaveCount(0);
});
