import { expect, test, type Page } from '@playwright/test';
import detail from './fixtures/mel0142-143-game.json';

// Card 540: polimento visual do site público no celular em pé e deitado.
const VIEWPORTS = [
  [375, 812], [844, 390], [390, 844], [768, 1024], [1115, 820], [1280, 800], [1552, 900], [1920, 1080],
] as const;

const featured = (i: number) => ({
  id: `g-${i}`, slug: i ? `jogo-${i}` : 'rocket-league', title: i ? `Jogo ${i}` : 'Rocket League',
  cover_url: null, banner_url: '/logo.png', platforms: [], genres: [], is_demo: false, status: 'available',
  status_label: 'Disponível', queue_size: 0, estimated_wait_minutes: null, starting_price_cents: 1000, price_per_minute_cents: 100,
  short_description: 'Futebol sobre rodas: acelere, marque gols incríveis e domine a arena!',
});

// A home junta destaque, `available_now` (até 12) e `featured_games` (até 6): o topo pode passar de 6 jogos.
async function mockPublicSite(page: Page, games = 6) {
  const list = Array.from({ length: games }, (_, i) => featured(i));
  await page.route('**/api/**', async (route) => {
    const p = new URL(route.request().url()).pathname;
    if (p === '/api/health') return route.fulfill({ json: { status: 'ok', database: true, payments_simulated: true } });
    if (p === '/api/maintenance') return route.fulfill({ json: { state: 'off' } });
    if (p === '/api/me/session') return route.fulfill({ json: { authenticated: false, user: null } });
    if (p === '/api/features') return route.fulfill({ json: { queue_mode_enabled: true, scheduled_mode_enabled: true, coupons_enabled: true } });
    if (p === '/api/catalog/home') {
      return route.fulfill({
        json: {
          demo_mode: false, sales_paused: false, featured: { ...featured(0), packages: [], console: { name: 'PS4-TDF-0001', available: true, status_label: 'disponível' } },
          featured_games: list.slice(0, 6), sections: { available_now: list }, live_queue: null,
        },
      });
    }
    if (p === '/api/catalog/games/rocket-league') {
      return route.fulfill({ json: { ...detail, slug: 'rocket-league', title: 'Rocket League', public_stream: null, rate_cents_per_minute: 100 } });
    }
    return route.fulfill({ json: {} });
  });
}

async function open(page: Page, width: number, height: number, path: string, games = 6) {
  await page.setViewportSize({ width, height });
  await mockPublicSite(page, games);
  await page.goto(path);
  await expect(page.getByText('Pagamentos em modo de teste: nenhuma cobrança real.')).toBeVisible();
}

const noHorizontalScroll = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth);

test.describe('Card 540: polimento visual do site público', () => {
  for (const [width, height] of VIEWPORTS) {
    test(`${width}x${height}: os 4 atalhos de minutos ficam em uma linha`, async ({ page }) => {
      await open(page, width, height, '/jogos/rocket-league');
      const chips = page.locator('.booking-chips > button');
      await expect(chips).toHaveCount(4);
      const tops = await chips.evaluateAll((els) => els.map((el) => Math.round(el.getBoundingClientRect().top)));
      expect(new Set(tops).size).toBe(1);
      expect(await noHorizontalScroll(page)).toBe(true);
    });

    test(`${width}x${height}: ícone do aviso de risco PSN fica junto do texto`, async ({ page }) => {
      await open(page, width, height, '/alugue-seu-console');
      const risk = page.locator('.rent-final-risk');
      await expect(risk).toBeVisible();
      const gap = await risk.evaluate((el) => {
        const icon = el.querySelector('svg')!.getBoundingClientRect();
        const range = document.createRange();
        range.selectNodeContents(el.querySelector('span')!.firstChild!);
        return range.getClientRects()[0].left - icon.right;
      });
      expect(gap).toBeGreaterThanOrEqual(4);
      expect(gap).toBeLessThanOrEqual(12);
      expect(await noHorizontalScroll(page)).toBe(true);
    });

    test(`${width}x${height}: controles do carrossel não cobrem o título`, async ({ page }) => {
      await open(page, width, height, '/');
      const nav = (await page.locator('.hero-nav').boundingBox())!;
      const title = (await page.locator('.hero h1').boundingBox())!;
      const overlaps = nav.x < title.x + title.width && title.x < nav.x + nav.width
        && nav.y < title.y + title.height && title.y < nav.y + nav.height;
      expect(overlaps).toBe(false);
      expect(await noHorizontalScroll(page)).toBe(true);
    });
  }

  test('844x390: a arte fica escurecida atrás do painel de pacotes do hero', async ({ page }) => {
    await open(page, 844, 390, '/');
    await expect(page.locator('.hero-panel .price-line')).toContainText(/R\$\s*1,00\/min/);
    // Menor opacidade do véu entre a borda esquerda do painel e o fim do hero.
    const alpha = await page.evaluate(() => {
      const art = document.querySelector('.hero-art.on') ?? document.querySelector('.hero-art')!;
      const box = art.getBoundingClientRect();
      const from = (document.querySelector('.hero-panel')!.getBoundingClientRect().left - box.left) / box.width;
      const stops = [...getComputedStyle(art, '::before').backgroundImage.matchAll(/rgba?\(([^)]+)\)\s+([\d.]+)%/g)]
        .map((m) => ({ at: Number(m[2]) / 100, a: Number(m[1].split(',')[3] ?? 1) }));
      const at = (x: number) => {
        const i = stops.findIndex((s) => s.at >= x);
        const [l, r] = [stops[i - 1] ?? stops[i], stops[i]];
        return r.at === l.at ? r.a : l.a + ((r.a - l.a) * (x - l.at)) / (r.at - l.at);
      };
      return Math.min(at(from), ...stops.filter((s) => s.at > from).map((s) => s.a));
    });
    expect(alpha).toBeGreaterThanOrEqual(0.8);
    const cta = (await page.locator('.hero-actions .btn-primary').boundingBox())!;
    expect(cta.y + cta.height).toBeLessThanOrEqual(390);
  });

  for (const games of [6, 9, 13]) {
    for (const [width, height] of [[375, 812], [390, 844], [844, 390]] as const) {
      test(`${width}x${height} com ${games} jogos: todo ponto do carrossel é alcançável e tem 44 px`, async ({ page }) => {
        await page.emulateMedia({ reducedMotion: 'reduce' });
        await open(page, width, height, '/', games);
        const dots = page.locator('.hero-dots button');
        await expect(dots).toHaveCount(games);
        const inside = async (i: number) => {
          const box = (await page.locator('.hero-dots').boundingBox())!;
          const dot = (await dots.nth(i).boundingBox())!;
          expect(dot.width).toBeGreaterThanOrEqual(44);
          expect(dot.height).toBeGreaterThanOrEqual(44);
          expect(dot.x).toBeGreaterThanOrEqual(box.x - 1);
          expect(dot.x + dot.width).toBeLessThanOrEqual(box.x + box.width + 1);
        };
        for (let i = 0; i < games; i++) {
          await dots.nth(i).click({ timeout: 3000 }); // falha se outro botão estiver por cima
          await expect(dots.nth(i)).toHaveAttribute('aria-current', 'true');
          await inside(i);
        }
        // Pelas setas, o ponto do jogo atual acompanha.
        await page.getByRole('button', { name: 'Próximo jogo' }).click();
        await expect(dots.nth(0)).toHaveAttribute('aria-current', 'true');
        await inside(0);
        const nav = (await page.locator('.hero-nav').boundingBox())!;
        const title = (await page.locator('.hero h1').boundingBox())!;
        expect(nav.y + nav.height).toBeLessThanOrEqual(title.y);
        expect(nav.x + nav.width).toBeLessThanOrEqual(width);
        expect(await noHorizontalScroll(page)).toBe(true);
      });
    }
  }

  test.describe('toque', () => {
    test.use({ hasTouch: true });
    test('375x812: arrastar a fileira de pontos não troca o jogo', async ({ page }) => {
      await page.emulateMedia({ reducedMotion: 'reduce' });
      await open(page, 375, 812, '/', 13);
      await page.locator('.hero-dots').evaluate((el) => {
        const touch = (x: number) => [new Touch({ identifier: 1, target: el, clientX: x, clientY: 0 })];
        el.dispatchEvent(new TouchEvent('touchstart', { bubbles: true, touches: touch(250) }));
        el.dispatchEvent(new TouchEvent('touchend', { bubbles: true, changedTouches: touch(100) }));
      });
      await expect(page.locator('.hero-dots button').nth(0)).toHaveAttribute('aria-current', 'true');
    });
  });
});
