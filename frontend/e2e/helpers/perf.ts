import type { Page } from '@playwright/test';

export type ApiCallMetric = {
  url: string;
  method: string;
  status: number;
  durationMs: number;
  transferSize: number;
};

export type PagePerfSample = {
  route: string;
  cacheMode: 'cold' | 'warm';
  ttfbMs: number;
  domContentLoadedMs: number;
  loadMs: number;
  lcpMs: number | null;
  shellVisibleMs: number;
  mainVisibleMs: number;
  transferredBytes: number;
  httpErrors: string[];
  duplicateRequests: string[];
  consoleErrors: string[];
  pageErrors: string[];
  apiCalls: ApiCallMetric[];
};

export function percentile(values: number[], p: number): number {
  if (!values.length) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const idx = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
  return Math.round(sorted[idx]);
}

export function median(values: number[]): number {
  return percentile(values, 50);
}

export async function measureRoutePerformance(
  page: Page,
  route: string,
  readySelector: string,
  cacheMode: 'cold' | 'warm',
  shellSelector = 'main h1, main h2, main form',
): Promise<PagePerfSample> {
  await page.addInitScript(() => {
    (window as unknown as { __lcpMs?: number | null }).__lcpMs = null;
    try {
      const po = new PerformanceObserver((list) => {
        const entries = list.getEntries();
        const last = entries[entries.length - 1];
        if (last) {
          (window as unknown as { __lcpMs?: number | null }).__lcpMs = Math.round(last.startTime);
        }
      });
      po.observe({ type: 'largest-contentful-paint', buffered: true });
    } catch {
      // Navegador sem suporte a LCP observer
    }
  });

  const apiTimings = new Map<object, number>();
  const apiCalls: ApiCallMetric[] = [];
  const httpErrors: string[] = [];
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  const requestCounts = new Map<string, number>();

  const onConsole = (msg: { type: () => string; text: () => string }) => {
    if (msg.type() === 'error') {
      consoleErrors.push(msg.text());
    }
  };
  const onPageError = (err: Error) => {
    pageErrors.push(err.message || String(err));
  };

  const onRequest = (req: { url: () => string; method: () => string }) => {
    const key = `${req.method()} ${req.url()}`;
    requestCounts.set(key, (requestCounts.get(key) || 0) + 1);
    if (req.url().includes('/api/')) {
      apiTimings.set(req, performance.now());
    }
  };

  const onResponse = async (res: { url: () => string; status: () => number; request: () => { method: () => string }; headers: () => Record<string, string> }) => {
    const status = res.status();
    if (status >= 400) {
      httpErrors.push(`${status} ${res.request().method()} ${new URL(res.url()).pathname}`);
    }
    if (res.url().includes('/api/')) {
      const start = apiTimings.get(res.request());
      const durationMs = start !== undefined ? Math.round(performance.now() - start) : 0;
      const contentLen = Number(res.headers()['content-length'] || '0');
      apiCalls.push({
        url: new URL(res.url()).pathname,
        method: res.request().method(),
        status,
        durationMs,
        transferSize: Number.isFinite(contentLen) ? contentLen : 0,
      });
    }
  };

  page.on('request', onRequest);
  page.on('response', onResponse);
  page.on('console', onConsole);
  page.on('pageerror', onPageError);

  const t0 = performance.now();
  await page.goto(route, { waitUntil: 'load' });
  await page.locator(shellSelector).first().waitFor({ state: 'visible', timeout: 15_000 });
  const shellVisibleMs = Math.round(performance.now() - t0);
  await page.locator(readySelector).first().waitFor({ state: 'visible', timeout: 15_000 });
  const mainVisibleMs = Math.round(performance.now() - t0);

  const navMetrics = await page.evaluate(() => {
    const nav = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined;
    const resources = performance.getEntriesByType('resource') as PerformanceResourceTiming[];
    const totalResBytes = resources.reduce((acc, r) => acc + (r.transferSize || 0), 0);
    return {
      ttfbMs: nav ? Math.round(nav.responseStart - nav.requestStart) : 0,
      domContentLoadedMs: nav ? Math.round(nav.domContentLoadedEventEnd) : 0,
      loadMs: nav ? Math.round(nav.loadEventEnd) : 0,
      transferredBytes: (nav?.transferSize || 0) + totalResBytes,
      lcpMs: (window as unknown as { __lcpMs?: number | null }).__lcpMs ?? null,
    };
  });

  page.off('request', onRequest);
  page.off('response', onResponse);
  page.off('console', onConsole);
  page.off('pageerror', onPageError);

  const duplicateRequests = Array.from(requestCounts.entries())
    .filter(([k, count]) => count > 1 && k.includes('/api/'))
    .map(([k, count]) => `${count}x ${k}`);

  return {
    route,
    cacheMode,
    ttfbMs: navMetrics.ttfbMs,
    domContentLoadedMs: navMetrics.domContentLoadedMs,
    loadMs: navMetrics.loadMs,
    lcpMs: navMetrics.lcpMs,
    shellVisibleMs,
    mainVisibleMs,
    transferredBytes: navMetrics.transferredBytes,
    httpErrors,
    duplicateRequests,
    consoleErrors,
    pageErrors,
    apiCalls,
  };
}
