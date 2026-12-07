import { test, expect } from '@playwright/test';
import { canRunExtendedDownload, measureDownload } from '../src/lib/networkDownload';

test.describe('BUG-0050: transporte de download', () => {
  test('Safari sem navigator.connection permite segunda rodada', () => {
    Object.defineProperty(globalThis, 'navigator', { configurable: true, value: {} });
    expect(canRunExtendedDownload()).toBe(true);
  });

  test('respeita economia de dados e rede celular conhecida', () => {
    for (const connection of [{ saveData: true }, { type: 'cellular' }, { type: 'none' }]) {
      Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { connection } });
      expect(canRunExtendedDownload()).toBe(false);
    }
  });

  test('repõe fluxos curtos até completar janela útil sem exceder orçamento', async () => {
    let now = 0;
    let requests = 0;
    let requestedBytes = 0;
    const originalFetch = globalThis.fetch;
    const originalPerformance = globalThis.performance;
    Object.defineProperty(globalThis, 'window', { configurable: true, value: { setTimeout, clearTimeout } });
    Object.defineProperty(globalThis, 'performance', { configurable: true, value: { now: () => now } });
    globalThis.fetch = async (input, init) => {
      requests++;
      const bytes = Number(new URL(String(input)).searchParams.get('bytes'));
      requestedBytes += bytes;
      let sent = false;
      return { ok: true, body: { getReader: () => ({
        async read() {
          if (init?.signal?.aborted || sent) return { done: true };
          sent = true;
          now += 200;
          return { done: false, value: new Uint8Array(bytes) };
        },
        async cancel() {}, releaseLock() {},
      }) } } as unknown as Response;
    };
    try {
      const result = await measureDownload({ streams: 4, streamBytes: 1_000_000, maxTotalBytes: 40_000_000 });
      expect(requests).toBeGreaterThan(4);
      expect(result.usefulDurationMs).toBeGreaterThanOrEqual(3000);
      expect(requestedBytes).toBeLessThanOrEqual(40_000_000);
    } finally {
      globalThis.fetch = originalFetch;
      Object.defineProperty(globalThis, 'performance', { configurable: true, value: originalPerformance });
    }
  });
});
