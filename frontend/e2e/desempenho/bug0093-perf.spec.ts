import { expect, test } from '@playwright/test';
import { getBaseUrl, isProductionTarget } from '../helpers/env';
import { measureRoutePerformance, median, percentile, type PagePerfSample } from '../helpers/perf';

const SAMPLES = Number(process.env.PERF_SAMPLES || (isProductionTarget() ? '3' : '5'));
const MAX_MEDIAN_MAIN_MS = Number(process.env.PERF_MAX_MAIN_MS || '5000');

// Nota sobre prontidão: na Home (/), o único <h1> é montado dentro de HeroCarousel somente após
// /api/catalog/home responder (page.tsx:50-53), enquanto <h2>/shell SSR aparecem no primeiro paint.
// Por isso medimos shell (prontidão inicial do conteúdo) separadamente de ready (título principal/hero).
const ROUTES = [
  { path: '/', shell: 'main h2', ready: 'h1' },
  { path: '/jogos', shell: 'main h1', ready: 'h1' },
  { path: '/como-funciona', shell: 'main h1', ready: 'h1' },
] as const;

test.describe('[BUG-0093] Desempenho de páginas e APIs (cache frio vs quente) @desempenho @prioridade', () => {
  const allSamples: PagePerfSample[] = [];

  test.afterAll(() => {
    if (!allSamples.length) return;
    const summary: Array<Record<string, unknown>> = [];
    for (const r of ROUTES) {
      for (const mode of ['cold', 'warm'] as const) {
        const group = allSamples.filter((s) => s.route === r.path && s.cacheMode === mode);
        if (!group.length) continue;
        summary.push({
          route: r.path,
          mode,
          n: group.length,
          ttfb_med: median(group.map((g) => g.ttfbMs)),
          ttfb_p95: percentile(group.map((g) => g.ttfbMs), 95),
          dcl_med: median(group.map((g) => g.domContentLoadedMs)),
          load_med: median(group.map((g) => g.loadMs)),
          lcp_med: median(group.map((g) => g.lcpMs ?? 0)),
          shell_med: median(group.map((g) => g.shellVisibleMs)),
          main_med: median(group.map((g) => g.mainVisibleMs)),
          main_p95: percentile(group.map((g) => g.mainVisibleMs), 95),
          kb_med: Math.round(median(group.map((g) => g.transferredBytes)) / 1024),
          dups: group[0]?.duplicateRequests.length ?? 0,
        });
      }
    }
    console.log(`\n=== [BUG-0093] Métricas de Desempenho (${getBaseUrl()}, n=${SAMPLES} por modo) ===`);
    console.table(summary);
  });

  for (const r of ROUTES) {
    test(`[BUG-0093][CT-01] Medir ${r.path} (cache frio e quente, n=${SAMPLES})`, async ({ browser }) => {
      const coldSamples: PagePerfSample[] = [];
      const warmSamples: PagePerfSample[] = [];

      // Cache frio: novo contexto limpo por amostra
      for (let i = 0; i < SAMPLES; i++) {
        const ctx = await browser.newContext();
        const page = await ctx.newPage();
        const sample = await measureRoutePerformance(page, r.path, r.ready, 'cold', r.shell);
        coldSamples.push(sample);
        allSamples.push(sample);
        await ctx.close();
      }

      // Cache quente: mesmo contexto reutilizado
      const warmCtx = await browser.newContext();
      const warmPage = await warmCtx.newPage();
      await warmPage.goto(r.path, { waitUntil: 'load' }); // aquece cache
      for (let i = 0; i < SAMPLES; i++) {
        const sample = await measureRoutePerformance(warmPage, r.path, r.ready, 'warm', r.shell);
        warmSamples.push(sample);
        allSamples.push(sample);
      }
      await warmCtx.close();

      for (const s of [...coldSamples, ...warmSamples]) {
        expect(s.httpErrors, `Erros HTTP em ${r.path} (${s.cacheMode})`).toEqual([]);
        expect(s.consoleErrors, `Erros de console em ${r.path} (${s.cacheMode})`).toEqual([]);
        expect(s.pageErrors, `Exceções JS em ${r.path} (${s.cacheMode})`).toEqual([]);
        expect(s.duplicateRequests, `Requisições API duplicadas em ${r.path}`).toEqual([]);
      }

      const coldMainMedian = median(coldSamples.map((s) => s.mainVisibleMs));
      const warmMainMedian = median(warmSamples.map((s) => s.mainVisibleMs));
      expect(coldMainMedian, `Mediana cold mainVisibleMs alta em ${r.path}`).toBeLessThanOrEqual(MAX_MEDIAN_MAIN_MS);
      expect(warmMainMedian, `Mediana warm mainVisibleMs alta em ${r.path}`).toBeLessThanOrEqual(MAX_MEDIAN_MAIN_MS);
    });
  }

  test('[BUG-0093][CT-02] Verificar hidratação / React #418 e console errors em /entrar (com e sem querystring)', async ({
    browser,
  }) => {
    const urls = ['/entrar', '/entrar?erro=google_cancelado', '/entrar?proximo=%2Fjogos'];
    for (const url of urls) {
      const ctx = await browser.newContext();
      const page = await ctx.newPage();
      const sample = await measureRoutePerformance(page, url, 'h1', 'cold', 'main h1');
      expect(sample.httpErrors, `Erros HTTP em ${url}`).toEqual([]);
      expect(
        sample.consoleErrors.filter((m) => /418|hydrat/i.test(m)),
        `Erro de hidratação React #418 em ${url}`,
      ).toEqual([]);
      expect(sample.consoleErrors, `Erros de console em ${url}`).toEqual([]);
      expect(sample.pageErrors, `Exceções JS em ${url}`).toEqual([]);
      await ctx.close();
    }
  });
});
