import { expect, test, type Page } from '@playwright/test';

const ALLOWED_HOSTS = new Set(['127.0.0.1', 'localhost']);
const FORBIDDEN_DOMAINS = ['timedefora.com.br', 'api.timedefora.com.br'];

function assertLocalBaseUrl(rawUrl: string): string {
  const parsed = new URL(rawUrl);
  const host = parsed.hostname.toLowerCase();
  if (FORBIDDEN_DOMAINS.some((d) => rawUrl.toLowerCase().includes(d)) || !ALLOWED_HOSTS.has(host)) {
    throw new Error(`[ABORTADO] Alvo proibido: ${rawUrl}. Este teste só pode rodar contra localhost/127.0.0.1.`);
  }
  return rawUrl.replace(/\/+$/, '');
}

const BASE_URL = assertLocalBaseUrl(process.env.E2E_BASE_URL || 'http://localhost:3000');
const MAX_USEFUL_MS = Number(process.env.PERF_PAGE_MAX_MS || '5000');
const TEST_EMAIL = process.env.PERF_EMAIL || process.env.E2E_USER_EMAIL || '';
const TEST_PASSWORD = process.env.PERF_PASSWORD || process.env.E2E_USER_PASSWORD || '';
const GAME_SLUG_ENV = process.env.PERF_GAME_SLUG || '';
const RESERVATION_ID_ENV = process.env.PERF_RESERVATION_ID || '';

const VIEWPORTS = [
  { name: 'desktop', width: 1280, height: 800 },
  { name: 'mobile', width: 390, height: 844 },
] as const;

type Metric = {
  viewport: string;
  route: string;
  usefulMs: number;
  dclMs: number;
  loadMs: number;
};

const metrics: Metric[] = [];

async function measurePage(page: Page, viewportName: string, route: string, readySelector: string): Promise<void> {
  const serverErrors: string[] = [];
  const onResponse = (resp: { url: () => string; status: () => number }) => {
    if (resp.status() >= 500) {
      serverErrors.push(`${resp.status()} ${resp.url()}`);
    }
  };
  page.on('response', onResponse);

  const t0 = Date.now();
  await page.goto(`${BASE_URL}${route}`, { waitUntil: 'domcontentloaded' });
  await page.locator(readySelector).first().waitFor({ state: 'visible', timeout: 15_000 });
  const usefulMs = Date.now() - t0;

  const nav = await page.evaluate(() => {
    const entry = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined;
    if (!entry) return { dclMs: 0, loadMs: 0 };
    return {
      dclMs: Math.round(entry.domContentLoadedEventEnd),
      loadMs: Math.round(entry.loadEventEnd),
    };
  });

  page.off('response', onResponse);
  expect(serverErrors, `Erros 5xx em ${route}`).toEqual([]);
  expect(usefulMs, `Tempo até conteúdo útil excedeu ${MAX_USEFUL_MS}ms em ${route} (${viewportName})`).toBeLessThanOrEqual(MAX_USEFUL_MS);

  metrics.push({
    viewport: viewportName,
    route,
    usefulMs,
    dclMs: nav.dclMs,
    loadMs: nav.loadMs,
  });
}

async function loginIfConfigured(page: Page): Promise<boolean> {
  if (!TEST_EMAIL || !TEST_PASSWORD) return false;
  await page.goto(`${BASE_URL}/entrar`, { waitUntil: 'domcontentloaded' });
  await page.locator('input[type="email"]').fill(TEST_EMAIL);
  await page.locator('input[type="password"]').fill(TEST_PASSWORD);
  await page.locator('button[type="submit"]').click();
  await page.waitForURL((url) => !url.pathname.startsWith('/entrar'), { timeout: 15_000 });
  return true;
}

test.describe('Desempenho de tela (localhost)', () => {
  test.afterAll(() => {
    if (!metrics.length) return;
    console.log('\n=== Relatório de Desempenho Frontend (ms) ===');
    console.table(metrics);
  });

  for (const vp of VIEWPORTS) {
    test(`mede conteúdo útil em ${vp.name} (${vp.width}x${vp.height})`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });

      // 1. Catálogo (/jogos)
      await measurePage(page, vp.name, '/jogos', 'h1');

      // Descobre slug do primeiro jogo no catálogo se não vier por env.
      let slug = GAME_SLUG_ENV;
      if (!slug) {
        const href = await page.locator('a[href^="/jogos/"]').first().getAttribute('href').catch(() => null);
        if (href) {
          slug = href.replace('/jogos/', '').split('?')[0];
        }
      }

      // 2. Página do jogo (/jogos/{slug})
      if (slug) {
        await measurePage(page, vp.name, `/jogos/${slug}`, 'h1');
      }

      // 3 & 4. Perfil (/perfil) e Sala de espera (/sessoes/{id} ou /sessoes)
      const logged = await loginIfConfigured(page);
      if (logged) {
        await measurePage(page, vp.name, '/perfil', 'h1');

        let reservationId = RESERVATION_ID_ENV;
        if (!reservationId) {
          await page.goto(`${BASE_URL}/sessoes`, { waitUntil: 'domcontentloaded' });
          const link = await page.locator('a[href^="/sessoes/"]').filter({ hasNotText: 'Histórico' }).first().getAttribute('href').catch(() => null);
          if (link) {
            reservationId = link.replace('/sessoes/', '').split('?')[0];
          }
        }
        const waitingRoute = reservationId ? `/sessoes/${reservationId}` : '/sessoes';
        await measurePage(page, vp.name, waitingRoute, 'h1');
      }
    });
  }
});
