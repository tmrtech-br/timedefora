import { expect, test, type Page } from '@playwright/test';
import game from './fixtures/mel0142-143-game.json';

const VIEWPORTS = [
  { name: '390x844', width: 390, height: 844 },
  { name: '844x390', width: 844, height: 390 },
  { name: '820x1180', width: 820, height: 1180 },
  { name: '1280x800', width: 1280, height: 800 },
  { name: '1440x900', width: 1440, height: 900 },
] as const;

const at = (minutes: number) => new Date(Date.parse('2099-01-01T15:00:00Z') + minutes * 60000).toISOString();

const SAMPLE_GAMES = [
  {
    id: 'g-rl',
    slug: 'rocket-league',
    title: 'Rocket League',
    cover_url: null,
    banner_url: '/logo.png',
    short_description: 'Futebol sobre rodas: acelere, marque gols incríveis e domine a arena!',
    platforms: [
      { code: 'ps4', name: 'PlayStation 4', family: 'playstation' },
      { code: 'ps5', name: 'PlayStation 5', family: 'playstation' },
    ],
    genres: ['Livre'],
    release_date: '2015-07-07',
    is_demo: false,
    status: 'available',
    status_label: 'Disponível',
    queue_size: 0,
    estimated_wait_minutes: null,
    next_start_at: null,
    starting_price_cents: 1000,
    price_per_minute_cents: 100,
    owner_label: 'Time de Fora',
    rating: 5,
    rating_count: 0,
    coming_soon: false,
  },
  ...['EA Sports FC 26', 'Hogwarts Legacy', "Marvel's Spider-Man 2", 'NBA 2K27', 'Red Dead Redemption', 'Uncharted: The Nathan Drake Collection'].map((title, i) => ({
    id: `g-${i + 2}`,
    slug: `jogo-${i + 2}`,
    title,
    cover_url: null,
    banner_url: null,
    short_description: 'Em breve.',
    platforms: [{ code: 'ps5', name: 'PlayStation 5', family: 'playstation' }],
    genres: ['Ação', 'Aventura'],
    release_date: null,
    is_demo: false,
    status: 'coming_soon',
    status_label: 'Em breve',
    queue_size: 0,
    estimated_wait_minutes: null,
    next_start_at: null,
    starting_price_cents: null,
    price_per_minute_cents: null,
    owner_label: null,
    rating: null,
    rating_count: null,
    coming_soon: true,
  })),
];

const ROCKET_DETAIL = {
  ...game,
  id: 'g-rl',
  slug: 'rocket-league',
  title: 'Rocket League',
  banner_url: '/logo.png',
  description:
    'Rocket League combina futebol e corridas automobilísticas em partidas eletrizantes, nas quais carros turbinados disputam a bola em arenas repletas de ação.\n\nAcelere, salte, realize manobras aéreas e marque gols espetaculares. Dispute partidas casuais ou competitivas e evolua no ranking.',
  rate_cents_per_minute: 100,
  public_stream: null,
  availability: {
    ...game.availability,
    server_time: at(0),
    consoles: game.availability.consoles.map((c) => ({
      ...c,
      queue_max_minutes: 600,
      now_status: { state: 'free', until: null, started_at: null, ends_at: null, slots: [at(30), at(60), at(120)], waiting: 0 },
    })),
  },
};

async function mockPublicSite(page: Page) {
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    const p = url.pathname;
    if (p === '/api/health') return route.fulfill({ json: { status: 'ok', database: true, payments_simulated: true } });
    if (p === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (p === '/api/me/session') return route.fulfill({ json: { authenticated: false, user: null } });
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
          featured: { ...SAMPLE_GAMES[0], packages: [], console: { name: 'PS4-TDF-0001', available: true, status_label: 'disponível' } },
          featured_games: SAMPLE_GAMES.slice(0, 6),
          sections: { available_now: [SAMPLE_GAMES[0]] },
          live_queue: null,
        },
      });
    }
    if (p === '/api/catalog/games') return route.fulfill({ json: SAMPLE_GAMES });
    if (p === '/api/catalog/filters') {
      return route.fulfill({
        json: {
          platforms: [
            { code: 'ps4', name: 'PlayStation 4', family: 'playstation' },
            { code: 'ps5', name: 'PlayStation 5', family: 'playstation' },
          ],
          genres: ['Ação', 'Aventura', 'Esporte', 'Livre'],
          statuses: { available: 'Disponível', coming_soon: 'Em breve' },
          owners: ['Thimy', 'TMA'],
        },
      });
    }
    if (p === '/api/catalog/games/rocket-league') return route.fulfill({ json: ROCKET_DETAIL });
    if (p === '/api/catalog/games/rocket-league/quote') {
      const minutes = Number(url.searchParams.get('minutes') || 10);
      return route.fulfill({
        json: {
          available: true,
          console_name: 'PS4-TDF-0001',
          starts_at: at(0),
          ends_at: at(minutes),
          price_cents: minutes * 100,
          timezone: 'America/Fortaleza',
        },
      });
    }
    return route.fulfill({ json: {} });
  });
}

test.describe('Card 535: ajustes visuais do site público (UX-03, 04, 06, 07, 08, 09)', () => {
  for (const vp of VIEWPORTS) {
    test(`${vp.name}: catálogo (/jogos) — preço dentro do card, selects com seta, rótulo sem corte e grade sem colunas estreitas`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await mockPublicSite(page);
      await page.goto('/jogos');
      await expect(page.locator('.game-card')).toHaveCount(SAMPLE_GAMES.length);
      await expect(page.getByText('Pagamentos em modo de teste: nenhuma cobrança real.')).toBeVisible();

      // Sem rolagem horizontal
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);

      // UX-03: preço/disponibilidade dentro da borda do .game-card
      const priceEl = page.locator('.games-grid .small.muted').first();
      await expect(priceEl).toBeVisible();
      expect(await priceEl.evaluate((el) => Boolean(el.closest('.game-card')))).toBe(true);

      // UX-04: botão de recolher barra lateral totalmente visível no desktop com banner de teste
      if (vp.width >= 1280) {
        const toggle = (await page.locator('.sidebar-toggle-bottom').boundingBox())!;
        expect(toggle.y + toggle.height).toBeLessThanOrEqual(vp.height);
      }

      // UX-06: selects com seta (background-image SVG) e select de proprietários sem truncamento em 390px
      if (vp.width <= 600) await page.locator('.filters-toggle').click();
      const selectChecks = await page.locator('.catalog-filters select').evaluateAll((els) =>
        els.map((el) => {
          const sel = el as HTMLSelectElement;
          const cs = getComputedStyle(sel);
          const text = sel.options[sel.selectedIndex]?.text || '';
          const canvas = document.createElement('canvas');
          const ctx = canvas.getContext('2d')!;
          ctx.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
          const textWidth = ctx.measureText(text).width;
          const avail = sel.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
          return { text, bgImage: cs.backgroundImage, truncated: textWidth > avail + 1 };
        }),
      );
      for (const s of selectChecks) {
        expect(s.bgImage).toContain('data:image/svg+xml');
        expect(s.truncated).toBe(false);
      }
      await expect(page.getByLabel('Proprietário').locator('option').first()).toHaveText('Proprietários');

      // UX-09: em 1440px, catálogo limita colunas para evitar cards estreitos (<= 5 colunas, largura >= 210px)
      if (vp.width === 1440) {
        const gridMetrics = await page.locator('.games-grid .game-card').evaluateAll((cards) => {
          const top = cards[0].getBoundingClientRect().top;
          const firstRow = cards.filter((c) => Math.abs(c.getBoundingClientRect().top - top) < 10);
          return { cols: firstRow.length, width: Math.round(firstRow[0].getBoundingClientRect().width) };
        });
        expect(gridMetrics.cols).toBeLessThanOrEqual(5);
        expect(gridMetrics.width).toBeGreaterThanOrEqual(210);
      }
    });

    test(`${vp.name}: home (/) e alvos de toque (UX-04, UX-07, UX-08)`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await mockPublicSite(page);
      await page.goto('/');
      const cta = page.locator('.hero-actions .btn-primary');
      await expect(cta).toBeVisible();
      await expect(page.getByText('Pagamentos em modo de teste: nenhuma cobrança real.')).toBeVisible();

      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);

      // UX-04: toggle lateral visível no desktop (1280 e 1440)
      if (vp.width >= 1280) {
        const toggle = (await page.locator('.sidebar-toggle-bottom').boundingBox())!;
        expect(toggle.y + toggle.height).toBeLessThanOrEqual(vp.height);
      }

      // UX-07: em 844x390, botão principal "Jogar agora" acima da dobra
      if (vp.width === 844 && vp.height === 390) {
        const ctaBox = (await cta.boundingBox())!;
        expect(ctaBox.y + ctaBox.height).toBeLessThanOrEqual(vp.height);
      }

      // UX-08: logo >= 44x44 no celular (390x844 e 844x390) e skip-link >= 44px de altura ao focar
      if (vp.width <= 760 || (vp.width <= 960 && vp.height <= 480)) {
        const logoBox = (await page.locator('header a.logo').boundingBox())!;
        expect(logoBox.width).toBeGreaterThanOrEqual(44);
        expect(logoBox.height).toBeGreaterThanOrEqual(44);
      }
      const skip = page.locator('a.skip-link');
      await skip.focus();
      const skipBox = (await skip.boundingBox())!;
      expect(skipBox.height).toBeGreaterThanOrEqual(44);
    });

    test(`${vp.name}: detalhe do jogo (/jogos/rocket-league) — sem "....", chips espaçados, 44px no mobile e Cupom alinhado em 1280`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await mockPublicSite(page);
      await page.goto('/jogos/rocket-league');
      await expect(page.locator('#reservar')).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);

      // UX-07: em 390px, o scrim vertical do banner (::after) é aplicado corretamente (não anulado pela regra base 90deg)
      if (vp.width <= 560) {
        const afterBg = await page.locator('.game-hero.has-banner').evaluate((el) => getComputedStyle(el, '::after').backgroundImage);
        expect(afterBg).not.toContain('90deg');
        expect(afterBg).toMatch(/linear-gradient\((?:180deg,\s*|to bottom,\s*)?rgba\(15,\s*12,\s*32,\s*0\.68\)/);
      }

      // UX-07: descrição truncada sem -webkit-line-clamp (evita "....") preservando o texto integral
      const desc = page.locator('.game-hero p').first();
      await expect(desc).toBeVisible();
      expect(await desc.textContent()).toBe(ROCKET_DETAIL.description);
      const clampState = await desc.evaluate((el) => ({
        lineClamp: getComputedStyle(el).webkitLineClamp,
        clipped: el.scrollHeight > el.clientHeight,
      }));
      expect(clampState.lineClamp).toBe('none');
      expect(clampState.clipped).toBe(true);
      await page.getByRole('button', { name: 'Ler mais' }).click();
      await expect(page.getByRole('button', { name: 'Ler menos' })).toBeVisible();
      expect(await desc.evaluate((el) => el.scrollHeight <= el.clientHeight + 2)).toBe(true);
      await page.getByRole('button', { name: 'Ler menos' }).click();

      // UX-08: botões de minutos espaçados (>= 5px) e >= 44x44 em 390x844 e 844x390
      const chips = await page.locator('.booking-chips > button').evaluateAll((els) =>
        els.map((el) => {
          const r = el.getBoundingClientRect();
          return { text: el.textContent?.trim(), w: r.width, h: r.height, left: r.left, right: r.right, top: r.top };
        }),
      );
      expect(chips).toHaveLength(4);
      for (let i = 0; i < chips.length - 1; i++) {
        if (vp.width >= 820) {
          expect(Math.abs(chips[i + 1].top - chips[i].top)).toBeLessThanOrEqual(2);
        }
        if (Math.abs(chips[i + 1].top - chips[i].top) < 5) {
          expect(chips[i + 1].left - chips[i].right).toBeGreaterThanOrEqual(4.5);
        }
      }
      if (vp.width <= 760 || (vp.width <= 960 && vp.height <= 480)) {
        for (const c of chips) {
          expect(c.w).toBeGreaterThanOrEqual(44);
          expect(c.h).toBeGreaterThanOrEqual(44);
        }
      }

      // UX-09: em 1280x800, Cupom (opcional) alinhado à esquerda sob Data quando quebra para a segunda linha
      if (vp.width === 1280) {
        const line = (await page.locator('.booking-line').boundingBox())!;
        const coupon = (await page.locator('#reservar .booking-line > .field', { hasText: 'Cupom' }).boundingBox())!;
        expect(Math.abs(coupon.x - line.x)).toBeLessThanOrEqual(1);
      }
    });
  }

  for (const width of [1115, 1199, 1552, 1600]) {
    test(`${width}x820: atalhos de minutos permanecem em linha única sem quebrar (RV788)`, async ({ page }) => {
      await page.setViewportSize({ width, height: 820 });
      await mockPublicSite(page);
      await page.goto('/jogos/rocket-league');
      await expect(page.locator('#reservar')).toBeVisible();
      const chips = await page.locator('.booking-chips > button').evaluateAll((els) =>
        els.map((el) => {
          const r = el.getBoundingClientRect();
          return { text: el.textContent?.trim(), top: r.top, left: r.left, right: r.right };
        }),
      );
      expect(chips).toHaveLength(4);
      for (let i = 0; i < chips.length - 1; i++) {
        expect(Math.abs(chips[i + 1].top - chips[i].top)).toBeLessThanOrEqual(2);
        expect(chips[i + 1].left - chips[i].right).toBeGreaterThanOrEqual(3.5);
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    });
  }

  for (const vp of [
    { name: '390x844', width: 390, height: 844 },
    { name: '844x390', width: 844, height: 390 },
  ]) {
    test(`${vp.name}: /alugue-seu-console link de risco PSN tem altura >= 44px (UX-08)`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await mockPublicSite(page);
      await page.goto('/alugue-seu-console');
      const link = page.locator('.rent-final-risk a');
      await expect(link).toBeVisible();
      const box = (await link.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(44);
    });
  }
});
