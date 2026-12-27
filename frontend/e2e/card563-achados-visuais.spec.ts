import { expect, test, type Page } from '@playwright/test';

const VIEWPORTS = [
  { name: '390x844', width: 390, height: 844, drawer: true },
  { name: '844x390', width: 844, height: 390, drawer: true },
  { name: '820x1180', width: 820, height: 1180, drawer: true },
  { name: '1440x900', width: 1440, height: 900, drawer: false },
] as const;

const AUTH_LABELS = ['Minhas filas', 'Sessões', 'Perfil', 'Configurações', 'Teclado e mouse'] as const;

const makeSlide = (pricePerMinuteCents: number | null) => ({
  id: 'g-rl',
  slug: 'rocket-league',
  title: 'Rocket League',
  cover_url: null,
  banner_url: '/logo.png',
  short_description: 'Futebol sobre rodas: acelere, marque gols incríveis e domine a arena!',
  platforms: [{ code: 'ps5', name: 'PlayStation 5', family: 'playstation' }],
  genres: ['Livre'],
  release_date: '2015-07-07',
  is_demo: false,
  status: 'available',
  status_label: 'Disponível',
  queue_size: 0,
  estimated_wait_minutes: null,
  next_start_at: null,
  starting_price_cents: pricePerMinuteCents,
  price_per_minute_cents: pricePerMinuteCents,
  owner_label: 'Time de Fora',
  rating: 5,
  rating_count: 0,
  coming_soon: false,
});

async function mockSite(
  page: Page,
  { authenticated = false, pricePerMinuteCents = 100 as number | null } = {},
) {
  const slide = makeSlide(pricePerMinuteCents);
  await page.route('**/api/**', async (route) => {
    const p = new URL(route.request().url()).pathname;
    if (p === '/api/health') return route.fulfill({ json: { status: 'ok', database: true, payments_simulated: true } });
    if (p === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (p === '/api/me/session') {
      return route.fulfill({
        json: authenticated
          ? {
              authenticated: true,
              user: {
                id: 'u-1',
                full_name: 'Jogador Teste',
                username: 'jogador',
                email: 'jogador@example.com',
                status: 'active',
                avatar_url: null,
                email_verified: true,
                roles: ['client'],
                mfa_enabled: false,
                mfa_verified: false,
                has_password: true,
                unread_notifications: 0,
                marketing_opt_in: false,
                created_at: '2026-01-01T00:00:00Z',
              },
            }
          : { authenticated: false, user: null },
      });
    }
    if (p === '/api/features') {
      return route.fulfill({
        json: {
          queue_mode_enabled: true,
          scheduled_mode_enabled: true,
          coupons_enabled: true,
          catalog_ratings_enabled: true,
          public_streams_enabled: false,
          controls_menu_enabled: true,
          owner_share_bps: 3000,
        },
      });
    }
    if (p === '/api/catalog/home') {
      return route.fulfill({
        json: {
          demo_mode: false,
          sales_paused: false,
          featured: { ...slide, packages: [], console: { name: 'PS5-TDF-0001', available: true, status_label: 'disponível' } },
          featured_games: [slide],
          sections: { available_now: [slide] },
          live_queue: null,
        },
      });
    }
    return route.fulfill({ json: {} });
  });
}

test.describe('Card 563: UX-02b, UX-10 e UX-08 residual', () => {
  for (const vp of VIEWPORTS) {
    test(`${vp.name}: UX-02b preço/min no hero, UX-10 cadeado nos atalhos autenticados e UX-08 alvos >= 44px no drawer`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await mockSite(page, { authenticated: false, pricePerMinuteCents: 100 });
      await page.goto('/');

      // UX-02a intacto + UX-02b preço por minuto sem placeholder interno
      await expect(page.getByText('Pagamentos em modo de teste: nenhuma cobrança real.')).toBeVisible();
      await expect(page.getByText('Pacotes ainda não configurados')).toHaveCount(0);
      await expect(page.locator('.hero-panel .price-line')).toContainText(/R\$\s*1,00\/min/);
      await expect(page.locator('.hero-panel hr')).toHaveCount(1);
      await expect(page.locator('.hero-panel')).toContainText('Livre agora');

      // Sem rolagem horizontal
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);

      // Abre o drawer em viewports <= 1024px
      if (vp.drawer) {
        await page.getByRole('button', { name: 'Abrir menu' }).click();
        await expect(page.locator('#player-sidebar.open')).toBeVisible();
      }

      // UX-10: 5 atalhos autenticados exibem cadeado discreto + sr-only ", requer login", Catálogo não
      const sidebar = page.locator('#player-sidebar');
      for (const label of AUTH_LABELS) {
        const link = sidebar.getByRole('link', { name: `${label}, requer login`, exact: true });
        await expect(link).toBeVisible();
        await expect(link).not.toHaveAttribute('title', /.+/);
        await expect(link.locator('.sr-only')).toHaveText(', requer login');
        await expect(link.locator('svg.side-lock')).toHaveAttribute('aria-hidden', 'true');
        const truncated = await link.locator('.sidebar-label').evaluate((el) => el.scrollWidth > el.clientWidth + 1);
        expect(truncated, `rótulo "${label}" não deve cortar em ${vp.name}`).toBe(false);
      }
      const catalogLink = sidebar.getByRole('link', { name: 'Catálogo', exact: true });
      await expect(catalogLink).toBeVisible();
      await expect(catalogLink.locator('svg.side-lock')).toHaveCount(0);

      // UX-08 residual: links no drawer móvel/tablet têm altura >= 44px
      if (vp.drawer) {
        const heights = await page.locator('#player-sidebar .side-links a').evaluateAll((els) =>
          els.filter((el) => el.checkVisibility()).map((el) => ({
            label: el.getAttribute('aria-label'),
            h: Math.round(el.getBoundingClientRect().height),
          })),
        );
        expect(heights.length).toBeGreaterThan(0);
        for (const item of heights) {
          expect(item.h, `${item.label} em ${vp.name}`).toBeGreaterThanOrEqual(44);
        }
      }

      // No desktop, testar também recolhimento da barra lateral sem overflow
      if (!vp.drawer) {
        await page.getByRole('button', { name: 'Recolher menu principal' }).click();
        await expect(page.locator('.shell.shell-sidebar-collapsed')).toBeVisible();
        await expect(sidebar.locator('svg.side-lock')).toHaveCount(5);
        expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
      }
    });
  }

  test('1440x900: UX-02b omite placeholder e <hr> quando não há pacotes nem preço por minuto', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await mockSite(page, { authenticated: false, pricePerMinuteCents: null });
    await page.goto('/');
    await expect(page.locator('.hero-panel')).toContainText('Livre agora');
    await expect(page.getByText('Pacotes ainda não configurados')).toHaveCount(0);
    await expect(page.locator('.hero-panel .price-line')).toHaveCount(0);
    await expect(page.locator('.hero-panel hr')).toHaveCount(0);
  });

  test('1440x900: UX-10 usuário autenticado não vê cadeados na barra lateral', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await mockSite(page, { authenticated: true, pricePerMinuteCents: 100 });
    await page.goto('/');
    await expect(page.locator('#player-sidebar')).toBeVisible();
    await expect(page.locator('#player-sidebar svg.side-lock')).toHaveCount(0);
    await expect(page.locator('#player-sidebar').getByRole('link', { name: 'Minhas filas', exact: true })).toBeVisible();
  });
});
