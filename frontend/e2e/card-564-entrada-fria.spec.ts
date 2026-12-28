import { expect, test } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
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

test('falha 404 ou erro de rede no chunk do assistente não derruba a home de usuário logado', async ({ page }) => {
  for (const mode of ['404', 'abort'] as const) {
    let blockedChunkCalls = 0;
    const pageErrors: string[] = [];
    const onPageError = (err: Error) => pageErrors.push(err.message || String(err));
    page.on('pageerror', onPageError);

    await installMockApi(page, makeUserSession(['client']), async ({ route, path, url }) => {
      if (path === '/api/maintenance') {
        await route.fulfill({ json: { state: 'off' } });
        return true;
      }
      if (path === '/api/ai/status') {
        await route.fulfill({ json: { enabled: true } });
        return true;
      }
      if (path === '/api/catalog/home' && url.searchParams.get('part') === 'public') {
        await route.fulfill({
          json: {
            demo_mode: false,
            sales_paused: false,
            featured: {
              ...sampleGame,
              packages: [{ minutes: 30, price_cents: 1200 }],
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

    await page.route('**/_next/static/chunks/*.js', async (route) => {
      const response = await route.fetch();
      const body = await response.text();
      if (/\/ai\/status|Assistente de d/.test(body)) {
        blockedChunkCalls += 1;
        if (mode === '404') {
          await route.fulfill({ status: 404, contentType: 'text/plain', body: 'not found' });
        } else {
          await route.abort('failed');
        }
        return;
      }
      await route.fulfill({ response, body });
    });

    await page.goto('/');
    await expect(page.locator('#hero-title')).toBeVisible();
    await expect(page.getByText('30 min — R$ 12')).toBeVisible();
    // Aguarda eventual tentativa de retry do chunk falhar sem derrubar a página.
    await page.waitForTimeout(1500);
    await expect(page.locator('#hero-title')).toBeVisible();
    await expect(page.getByText(/couldn't load|application error/i)).toHaveCount(0);
    expect(blockedChunkCalls, `chunk do assistente deve ter sido interceptado (${mode})`).toBeGreaterThanOrEqual(1);
    expect(pageErrors, `sem pageerror ao falhar chunk do assistente (${mode})`).toEqual([]);

    page.off('pageerror', onPageError);
    await page.unrouteAll({ behavior: 'ignoreErrors' });
  }
});

test('botão Assistir ao vivo continua disponível quando /features falha', async ({ page }) => {
  await installMockApi(page, { authenticated: false }, async ({ route, path, url }) => {
    if (path === '/api/maintenance') {
      await route.fulfill({ json: { state: 'off' } });
      return true;
    }
    if (path === '/api/features') {
      await route.fulfill({ status: 503, json: { detail: 'indisponível' } });
      return true;
    }
    if (path === '/api/catalog/home' && url.searchParams.get('part') === 'public') {
      await route.fulfill({
        json: {
          demo_mode: false,
          sales_paused: false,
          featured: {
            ...sampleGame,
            packages: [{ minutes: 30, price_cents: 1200 }],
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
    if (path === `/api/catalog/games/${sampleGame.slug}`) {
      await route.fulfill({
        json: {
          ...sampleGame,
          packages: [{ minutes: 30, price_cents: 1200 }],
          public_stream: { status: 'live' },
        },
      });
      return true;
    }
    return false;
  });

  await page.goto('/');
  await expect(page.getByRole('link', { name: /Assistir ao vivo/i })).toBeVisible();
});

test('carrossel com movimento reduzido pré-carrega próximo banner ao focar/passar nos controles (B1)', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const secondGame = {
    ...sampleGame,
    id: 'g-564-2',
    slug: 'ea-sports-fc-26',
    title: 'EA Sports FC 26',
    cover_url: '/catalogo/ea-sports-fc-26-capa.webp',
    banner_url: '/catalogo/ea-sports-fc-26-banner.webp',
  };
  await installMockApi(page, { authenticated: false }, async ({ route, path, url }) => {
    if (path === '/api/maintenance') {
      await route.fulfill({ json: { state: 'off' } });
      return true;
    }
    if (path === '/api/catalog/home' && url.searchParams.get('part') === 'public') {
      await route.fulfill({
        json: {
          demo_mode: false,
          sales_paused: false,
          featured: {
            ...sampleGame,
            packages: [{ minutes: 30, price_cents: 1200 }],
            console: { name: 'PS5-01', available: true, status_label: 'disponível' },
          },
          featured_games: [sampleGame, secondGame],
          sections: { available_now: [sampleGame, secondGame] },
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
  await expect(page.locator('#hero-title')).toBeVisible();
  // Hover no botão "Próximo jogo" adianta o banner do 2º slide mesmo com reduced-motion.
  await page.getByRole('button', { name: 'Próximo jogo' }).hover();
  await expect(page.locator('img[src="/catalogo/ea-sports-fc-26-banner.webp"]').first()).toBeAttached();
});
