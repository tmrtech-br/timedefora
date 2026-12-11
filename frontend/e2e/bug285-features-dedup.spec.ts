import { expect, test, type Page } from '@playwright/test';

const MOCK_FEATURES = {
  ps5_psn_enabled: false,
  psapp_link_enabled: false,
  sales_paused: false,
  sales_paused_reason: '',
  signup_enabled: true,
  google_login_enabled: true,
  queue_mode_enabled: true,
  scheduled_mode_enabled: true,
  coupons_enabled: true,
  keyboard_mouse_enabled: true,
  controls_menu_enabled: true,
  public_streams_enabled: true,
  support_tickets_enabled: true,
  support_attachments_enabled: true,
  share_button_enabled: false,
  card_payments_enabled: false,
  disabled_platforms: [],
  game_image_rights_enabled: true,
  catalog_ratings_enabled: true,
  instagram_handle: 'timedefora.teste',
  owner_share_bps: 7000,
  support_hours_text: 'Seg a Sex, 9h às 18h',
  min_download_mbps: 50,
  max_rtt_ms: 100,
  max_jitter_ms: 30,
  max_packet_loss_pct: 2,
};

function makeGame(index: number) {
  return {
    id: `g-${index}`,
    slug: `jogo-${index}`,
    title: `Jogo Teste ${index}`,
    cover_url: null,
    banner_url: null,
    short_description: `Descrição do jogo ${index}`,
    platforms: [{ code: 'PS5', name: 'PlayStation 5', family: 'playstation' }],
    genres: ['Ação'],
    release_date: '2026-01-01',
    is_demo: false,
    status: 'available',
    status_label: 'Livre agora',
    queue_size: 0,
    estimated_wait_minutes: 0,
    next_start_at: null,
    starting_price_cents: 3000,
    coming_soon: false,
    owner_label: 'Locadora Teste',
    rating: 4.8,
    rating_count: 12,
  };
}

const GAMES = Array.from({ length: 6 }, (_, i) => makeGame(i + 1));

async function setupRouteMocks(
  page: Page,
  options: {
    features?: Record<string, unknown>;
    authenticated?: boolean;
  } = {},
) {
  const featuresPayload = options.features ?? MOCK_FEATURES;
  let featuresCalls = 0;
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];

  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text());
  });
  page.on('pageerror', (err) => {
    pageErrors.push(err.message || String(err));
  });

  await page.route('**/api/**', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    const method = req.method().toUpperCase();

    if (path === '/api/features' && method === 'GET') {
      featuresCalls += 1;
      return route.fulfill({ json: featuresPayload });
    }
    if (path === '/api/maintenance') {
      return route.fulfill({ json: { state: 'off' } });
    }
    if (path === '/api/me/session') {
      if (options.authenticated) {
        return route.fulfill({
          json: {
            authenticated: true,
            user: {
              id: 'u-1',
              full_name: 'Jogador Teste',
              username: 'jogador_teste',
              email: 'jogador@teste.local',
              status: 'active',
              avatar_url: null,
              email_verified: true,
              roles: ['client'],
              mfa_enabled: false,
              mfa_verified: false,
              has_password: true,
              unread_notifications: 0,
              marketing_opt_in: false,
              created_at: '2026-11-01T00:00:00Z',
            },
          },
        });
      }
      return route.fulfill({ json: { authenticated: false } });
    }
    if (path === '/api/health') {
      return route.fulfill({
        json: {
          status: 'ok',
          database: true,
          env: 'test',
          payment_provider: 'simulated',
          payments_simulated: true,
          email_provider: 'dev',
          real_consoles_validated: false,
        },
      });
    }
    if (path === '/api/catalog/home') {
      return route.fulfill({
        json: {
          demo_mode: false,
          sales_paused: false,
          featured: {
            ...GAMES[0],
            packages: [
              { minutes: 10, price_cents: 3000 },
              { minutes: 30, price_cents: 5000 },
            ],
            console: { name: 'PS5-01', available: true, status_label: 'Livre agora' },
          },
          featured_games: GAMES,
          sections: { available_now: GAMES },
          live_queue: null,
        },
      });
    }
    if (path === '/api/catalog/games') {
      return route.fulfill({ json: GAMES });
    }
    if (path === '/api/catalog/filters') {
      return route.fulfill({
        json: {
          platforms: [{ code: 'PS5', name: 'PlayStation 5', family: 'playstation' }],
          genres: ['Ação'],
          statuses: { available: 'Livre agora' },
          owners: ['Locadora Teste'],
        },
      });
    }
    if (path === '/api/me/controls') {
      return route.fulfill({ json: { bindings: {}, custom: false, mouse_sensitivity: 1 } });
    }
    if (path === '/api/me/favorites') {
      return route.fulfill({ json: [] });
    }
    return route.fulfill({ json: {} });
  });

  return {
    getFeaturesCalls: () => featuresCalls,
    consoleErrors,
    pageErrors,
  };
}

test.describe('[BUG-285] Deduplicação de GET /api/features por carregamento de rota', () => {
  const routes = [
    { path: '/', readySelector: 'h1', expectedText: 'timedefora', waitCards: true },
    { path: '/jogos', readySelector: 'h1', expectedText: 'Catálogo de jogos', waitCards: true },
    { path: '/como-funciona', readySelector: 'h1', expectedText: 'Como funciona', waitCards: false },
  ] as const;

  for (const r of routes) {
    test(`dispara exatamente 1 GET /api/features ao carregar ${r.path}`, async ({ page }) => {
      const tracker = await setupRouteMocks(page);

      await page.goto(r.path, { waitUntil: 'networkidle' });
      await expect(page.locator(r.readySelector).first()).toContainText(r.expectedText);
      if (r.waitCards) {
        await expect(page.locator('.games-grid .game-card')).toHaveCount(6);
      }

      // Garante que as flags continuam aplicadas corretamente na interface
      await expect(page.locator('.sidebar').getByRole('link', { name: 'Teclado e mouse' })).toBeVisible();
      await expect(page.locator('.footer-legal')).toContainText('@timedefora.teste');
      if (r.waitCards) {
        await expect(page.locator('.game-card .game-rating').first()).toBeVisible();
      }

      expect(tracker.consoleErrors, `Erros de console em ${r.path}`).toEqual([]);
      expect(tracker.pageErrors, `Exceções JS em ${r.path}`).toEqual([]);
      expect(
        tracker.getFeaturesCalls(),
        `Esperado exatamente 1 GET /api/features em ${r.path}`,
      ).toBe(1);
    });
  }

  test('dispara exatamente 1 GET /api/features em /controles autenticado e respeita flags desativadas', async ({ page }) => {
    const tracker = await setupRouteMocks(page, {
      authenticated: true,
      features: {
        ...MOCK_FEATURES,
        controls_menu_enabled: false,
        catalog_ratings_enabled: false,
      },
    });

    await page.goto('/controles', { waitUntil: 'networkidle' });
    await expect(page.getByText('A personalização de teclado e mouse está desativada.')).toBeVisible();
    await expect(page.locator('.sidebar').getByRole('link', { name: 'Teclado e mouse' })).toHaveCount(0);

    await page.locator('.top-nav').getByRole('link', { name: 'Jogos' }).click();
    await expect(page).toHaveURL(/\/jogos$/);
    await expect(page.locator('.games-grid .game-card')).toHaveCount(6);
    await expect(page.locator('.game-card .game-rating')).toHaveCount(0);

    expect(tracker.consoleErrors).toEqual([]);
    expect(tracker.pageErrors).toEqual([]);
    expect(tracker.getFeaturesCalls()).toBe(1);
  });
});
