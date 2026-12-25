import { expect, test, type Page, type Route } from '@playwright/test';
import { selectQueueMinutes, SHOTS } from './helpers';

const FEATURES = {
  sales_paused: false,
  sales_paused_reason: '',
  signup_enabled: true,
  google_login_enabled: false,
  queue_mode_enabled: true,
  scheduled_mode_enabled: true,
  coupons_enabled: false,
  keyboard_mouse_enabled: false,
  controls_menu_enabled: false,
  public_streams_enabled: true,
  support_tickets_enabled: true,
  share_button_enabled: false,
  disabled_platforms: [],
};

const PS = (code: string, name: string, family: string) => [{ code, name, family }];

const GAMES = [
  { id: 'gta', slug: 'gta-vi', title: 'GTA VI', cover_url: null, banner_url: null, short_description: 'Ação', platforms: PS('PS5', 'PlayStation 5', 'playstation'), genres: ['ação'], release_date: null, is_demo: false, status: 'available', status_label: 'Disponível', queue_size: 0, estimated_wait_minutes: null, next_start_at: null, starting_price_cents: 3000 },
  { id: 'zelda', slug: 'zelda', title: 'Zelda', cover_url: null, banner_url: null, short_description: 'Aventura', platforms: PS('PS5', 'PlayStation 5', 'playstation'), genres: ['aventura'], release_date: null, is_demo: false, status: 'available', status_label: 'Disponível', queue_size: 0, estimated_wait_minutes: null, next_start_at: null, starting_price_cents: 3000 },
  { id: 'gow', slug: 'god-of-war', title: 'God of War', cover_url: null, banner_url: null, short_description: 'Ação', platforms: PS('PS5', 'PlayStation 5', 'playstation'), genres: ['ação'], release_date: null, is_demo: false, status: 'available', status_label: 'Disponível', queue_size: 1, estimated_wait_minutes: null, next_start_at: null, starting_price_cents: 3000 },
  { id: 'spider', slug: 'spider-man', title: 'Spider-Man', cover_url: null, banner_url: null, short_description: 'Ação', platforms: PS('PS5', 'PlayStation 5', 'playstation'), genres: ['ação'], release_date: null, is_demo: false, status: 'available', status_label: 'Disponível', queue_size: 0, estimated_wait_minutes: null, next_start_at: null, starting_price_cents: 3000 },
  { id: 'forza', slug: 'forza', title: 'Forza', cover_url: null, banner_url: null, short_description: 'Corrida', platforms: PS('NSW', 'Nintendo Switch', 'nintendo'), genres: ['corrida'], release_date: null, is_demo: false, status: 'available', status_label: 'Disponível', queue_size: 0, estimated_wait_minutes: null, next_start_at: null, starting_price_cents: 3000 },
  { id: 'fc', slug: 'ea-fc', title: 'EA FC', cover_url: null, banner_url: null, short_description: 'Esporte', platforms: PS('PS5', 'PlayStation 5', 'playstation'), genres: ['esporte'], release_date: null, is_demo: false, status: 'available', status_label: 'Disponível', queue_size: 0, estimated_wait_minutes: null, next_start_at: null, starting_price_cents: 3000 },
];

function json(route: Route, body: unknown) {
  return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
}

/** A compilação fria passa de 5 s. Espera a URL mudar (commit) e só então afirma no prazo normal. */
async function arrive(page: Page, url: RegExp) {
  await page.waitForURL(url, { waitUntil: 'commit' });
}

function homePayload() {
  const featured = GAMES.find((game) => game.slug === 'zelda')!;
  return {
    demo_mode: false,
    sales_paused: false,
    featured: {
      ...featured,
      packages: [{ minutes: 10, price_cents: 3000 }, { minutes: 30, price_cents: 5000 }],
      console: { name: 'Console', available: true, status_label: 'Livre' },
    },
    featured_games: GAMES,
    live_queue: null,
  };
}

function gameDetail(slug: string) {
  const game = GAMES.find((item) => item.slug === slug);
  if (!game) return null;
  return {
    ...game,
    rate_cents_per_minute: 0,
    description: `${game.title} no catálogo.`,
    age_rating: null,
    requirements: '',
    min_minutes: 10,
    max_minutes: 120,
    packages: [{ minutes: 10, price_cents: 3000, promotion: false }, { minutes: 30, price_cents: 5000, promotion: false }],
    availability: {
      server_time: new Date().toISOString(),
      notice: 'Horários estimados.',
      consoles: [{
        console_id: 'console',
        console_name: 'Console de teste',
        messages: [],
        queue_size: game.queue_size,
        playing_now: null,
        current_window: null,
        next_window: null,
        packages: [
          { minutes: 10, price_cents: 3000, fits: true, estimated_start_at: null, estimated_end_at: null },
          { minutes: 30, price_cents: 5000, fits: true, estimated_start_at: null, estimated_end_at: null },
        ],
        queue: [],
      }],
    },
    public_stream: { provider: 'external', channel_name: null, external_url: 'https://example.invalid', status: 'live' },
    is_favorite: false,
    commercially_licensed: true,
    cancellation_policy: null,
  };
}

test.beforeEach(async ({ context }) => {
  await context.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path === '/api/maintenance') return json(route, { state: 'off' });
    if (path === '/api/health') return json(route, { payment_provider: 'mercadopago', payments_simulated: true });
    if (path === '/api/features') return json(route, FEATURES);
    if (path === '/api/me/session') return json(route, { authenticated: false });
    if (path === '/api/catalog/home') return json(route, homePayload());
    if (path === '/api/catalog/filters') return json(route, {
      platforms: [
        { code: 'PS5', name: 'PlayStation 5', family: 'playstation' },
        { code: 'NSW', name: 'Nintendo Switch', family: 'nintendo' },
      ],
      genres: ['ação', 'aventura', 'corrida', 'esporte'],
      statuses: {},
      owners: [],
    });
    if (path === '/api/catalog/games') {
      const q = (url.searchParams.get('q') || '').toLowerCase();
      const platform = url.searchParams.get('platform') || '';
      return json(route, GAMES.filter((game) => {
        const text = `${game.title} ${game.genres.join(' ')}`.toLowerCase();
        if (q && !text.includes(q)) return false;
        if (platform && !game.platforms.some((item) => item.family === platform)) return false;
        return true;
      }));
    }
    const detail = path.match(/^\/api\/catalog\/games\/([^/]+)$/);
    if (detail) {
      const body = gameDetail(decodeURIComponent(detail[1]));
      return json(route, body ?? {});
    }
    if (/^\/api\/catalog\/games\/[^/]+\/quote$/.test(path)) return json(route, { available: true, price_cents: 3000 });
    return json(route, []);
  });
});

test.describe('Página inicial e navegação', () => {
  test('home desktop apresenta marca, destaque e catálogo sem overflow', async ({ page }) => {
    await page.setViewportSize({ width: 1536, height: 864 });
    await page.goto('/');
    const home = await page.evaluate(async () => (await fetch('/api/catalog/home')).json());
    expect(home.featured?.title).toBeTruthy();
    const hero = page.locator('.hero');
    await expect(hero.getByRole('heading', { level: 1 })).toHaveText('timedefora');
    await expect(hero.locator('.hero-feature')).toContainText(home.featured.title);
    await expect(page.locator('.hero-panel .price-line')).toHaveCount(2);
    await expect(page.locator('.hero-panel')).toContainText('10 min — R$ 30');
    await expect(page.locator('.hero-panel')).toContainText('30 min — R$ 50');
    await expect(page.locator('.hero-panel')).toContainText(/Fila:|Livre agora|Indisponível/);
    await expect(page.locator('.games-grid .game-card')).toHaveCount(6);
    for (const t of ['GTA VI', 'Zelda', 'God of War', 'Spider-Man', 'Forza', 'EA FC']) await expect(page.locator('.games-grid')).toContainText(t);
    await expect(page.locator('.live-panel')).toContainText(/Jogando agora|Nenhuma fila ativa/);
    await expect(page.locator('.how-panel')).toContainText('3. Jogue no navegador');
    await expect(page.locator('.footer')).toContainText('A locadora voltou. Agora na sua casa.');
    await expect(page.locator('.side-links > a.active')).toHaveText('Catálogo');
    await expect(page.locator('.top-nav a.active')).toHaveText('Início');
    const sw = await page.evaluate(() => document.documentElement.scrollWidth);
    expect(sw).toBeLessThanOrEqual(1536);
    await page.screenshot({ path: `${SHOTS}/01-home-desktop.png` });
  });

  test('home mobile sem rolagem horizontal', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto('/');
    await expect(page.locator('.games-grid .game-card')).toHaveCount(6);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
    await page.screenshot({ path: `${SHOTS}/02-home-mobile.png`, fullPage: true });
    await page.getByRole('button', { name: 'Abrir menu' }).click();
    await expect(page.locator('.sidebar.open')).toBeVisible();
    await page.screenshot({ path: `${SHOTS}/03-menu-mobile.png` });
    await page.keyboard.press('Escape');
    await expect(page.getByRole('button', { name: 'Abrir menu' })).toBeFocused();
  });

  test('botões e links levam ao destino correto', async ({ page }) => {
    await page.setViewportSize({ width: 1536, height: 864 });
    // Várias rotas compilam frias neste teste ( /jogos/zelda levou 23 s ). O prazo de cada asserção continua 5 s.
    test.setTimeout(240_000);
    const cases: [string, RegExp][] = [['Jogos', /\/jogos$/], ['Como Funciona', /\/como-funciona$/], ['Suporte', /\/suporte$/]];
    for (const [label, url] of cases) {
      await page.goto('/');
      await expect(page.getByRole('heading', { name: 'timedefora' })).toBeVisible();
      await page.locator('.top-nav').getByRole('link', { name: label }).click();
      // A primeira compilação de /como-funciona levou 25,2 s neste dev server; 20 s encerrava antes do 200.
      await expect(page).toHaveURL(url, { timeout: 40_000 });
    }
    await page.goto('/');
    await expect(page.getByRole('heading', { name: 'timedefora' })).toBeVisible();
    await page.getByRole('link', { name: 'Entrar' }).click();
    await arrive(page, /\/entrar/);
    await expect(page).toHaveURL(/\/entrar/);
    await page.goto('/');
    await expect(page.getByRole('heading', { name: 'timedefora' })).toBeVisible();
    await page.getByRole('link', { name: 'Cadastrar' }).click();
    await arrive(page, /\/cadastrar/);
    await expect(page.getByRole('heading', { name: 'Criar conta' })).toBeVisible();
    await page.goto('/');
    await page.getByRole('link', { name: 'Ver detalhes de Zelda' }).click();
    await arrive(page, /\/jogos\/zelda$/);
    await expect(page).toHaveURL(/\/jogos\/zelda$/);
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Zelda');
    await page.goto('/');
    await page.getByRole('link', { name: 'Assistir ao vivo' }).click();
    await arrive(page, /\/jogos\/[^/#]+#ao-vivo$/);
    await expect(page).toHaveURL(/\/jogos\/[^/#]+#ao-vivo$/);
    await expect(page.locator('#ao-vivo')).toContainText('Somente espectadores');
    await page.goto('/');
    await page.getByRole('link', { name: 'Jogar agora' }).click();
    await arrive(page, /\/jogos\/[^/#]+#reservar$/);
    await expect(page).toHaveURL(/\/jogos\/[^/#]+#reservar$/);
    await expect(page.locator('#reservar')).toBeVisible();
    const games = await page.evaluate(async () => (await fetch('/api/catalog/games')).json());
    const available = games.find((game: { status: string }) => game.status === 'available');
    expect(available).toBeTruthy();
    await page.goto(`/jogos/${available.slug}#reservar`);
    await selectQueueMinutes(page, 10);
    await page.getByRole('button', { name: 'Entrar para reservar' }).click();
    await arrive(page, /\/cadastrar/);
    await expect(page).toHaveURL(/\/cadastrar/);
    for (const p of ['/minhas-filas', '/sessoes', '/perfil', '/configuracoes']) {
      await page.goto(p);
      await arrive(page, /\/entrar\?proximo=/);
      await expect(page).toHaveURL(/\/entrar\?proximo=/);
    }
  });

  test('catálogo filtra e mostra estado vazio', async ({ page }) => {
    await page.goto('/jogos');
    await expect(page.locator('.game-card').filter({ hasText: 'Forza' })).toBeVisible();
    await page.getByPlaceholder('Buscar jogos ou gêneros…').fill('corrida');
    await expect(page.locator('.game-card')).toHaveCount(1);
    await expect(page.locator('.game-card')).toContainText('Forza');
    await page.getByPlaceholder('Buscar jogos ou gêneros…').fill('zzzz');
    await expect(page.getByText('Nenhum jogo encontrado')).toBeVisible();
    await page.getByPlaceholder('Buscar jogos ou gêneros…').fill('');
    await page.locator('select').first().selectOption('nintendo');
    await expect(page.locator('.game-card')).toHaveCount(1);
    await page.screenshot({ path: `${SHOTS}/04-catalogo.png`, fullPage: true });
  });
});
