import { expect, test } from '@playwright/test';
import {
  averageLatencyAfterFirst,
  calculateUploadMbps,
  classifyDownload,
  classifyUpload,
  type DownloadChunk,
  floorTenths,
  type UploadSample,
  windowedMbps,
} from '../src/lib/networkMeasure';

test.describe('OwnerReviewPanel — cálculo isolado da medição oficial', () => {
  test('janela lenta no início (primeiro 1 s) não conta no download nem no upload', () => {
    const dlChunks: DownloadChunk[] = [
      { t: 200, bytes: 50_000 },
      { t: 700, bytes: 50_000 },
      // Após 1000 ms: 1_875_000 bytes a cada 250 ms = 60 Mbps
      { t: 1100, bytes: 1_875_000 },
      { t: 1350, bytes: 1_875_000 },
      { t: 1600, bytes: 1_875_000 },
      { t: 1850, bytes: 1_875_000 },
      { t: 2100, bytes: 1_875_000 },
      { t: 2350, bytes: 1_875_000 },
      { t: 2600, bytes: 1_875_000 },
    ];
    const dl = windowedMbps(dlChunks, 0, 1000, 250, false, true);
    expect(dl.mbps).toBe(60);
    expect(classifyDownload(dl, 50)).toBe('good');

    const upSamples: UploadSample[] = [
      { start: 0, t: 800, bytes: 100_000, ok: true },
      // Após 1000 ms: 10 MB em 4000 ms úteis = 20 Mbps
      { start: 1000, t: 2000, bytes: 2_500_000, ok: true },
      { start: 2000, t: 3000, bytes: 2_500_000, ok: true },
      { start: 3000, t: 4000, bytes: 2_500_000, ok: true },
      { start: 4000, t: 5000, bytes: 2_500_000, ok: true },
    ];
    const up = calculateUploadMbps(upSamples, 0, 1000, false);
    expect(up.usefulBytes).toBe(10_000_000);
    expect(up.usefulDurationMs).toBe(4000);
    expect(up.mbps).toBe(20);
    expect(classifyUpload(up, 15)).toBe('good');
  });

  test('50 MB em 8 s úteis resulta em exatamente 50 Mbps', () => {
    const dlChunks: DownloadChunk[] = [];
    // 32 janelas de 250 ms = 8000 ms úteis; 32 * 1_562_500 = 50_000_000 bytes
    for (let i = 0; i < 32; i++) {
      dlChunks.push({ t: 1000 + i * 250 + 100, bytes: 1_562_500 });
    }
    dlChunks.push({ t: 9000, bytes: 1 }); // fecha a 32ª janela completa em usefulDurationMs = 8000
    const dl = windowedMbps(dlChunks, 0, 1000, 250, false, true);
    expect(dl.windowCount).toBe(32);
    expect(dl.usefulDurationMs).toBe(8000);
    expect(dl.mbps).toBe(50);
    expect(classifyDownload(dl, 50)).toBe('good');

    const upSamples: UploadSample[] = [];
    // 50 POSTs de 1 MB = 50_000_000 bytes em 8000 ms úteis (t = 1160 .. 9000)
    for (let i = 1; i <= 50; i++) {
      upSamples.push({ start: 1000 + (i - 1) * 160, t: 1000 + i * 160, bytes: 1_000_000, ok: true });
    }
    const up = calculateUploadMbps(upSamples, 0, 1000, false);
    expect(up.usefulBytes).toBe(50_000_000);
    expect(up.usefulDurationMs).toBe(8000);
    expect(up.mbps).toBe(50);
    expect(classifyUpload(up, 15)).toBe('good');
  });

  test('POST sem response.ok fica fora da contagem e falha total dá inconclusivo', () => {
    const mixed: UploadSample[] = [
      { start: 1500, t: 2000, bytes: 1_000_000, ok: false },
      { start: 2000, t: 2500, bytes: 1_000_000, ok: true },
      { start: 2500, t: 3000, bytes: 1_000_000, ok: false },
      { start: 3000, t: 3500, bytes: 1_000_000, ok: true },
      { start: 4000, t: 5000, bytes: 1_000_000, ok: true },
    ];
    const res = calculateUploadMbps(mixed, 0, 1000, false);
    expect(res.sampleCount).toBe(3);
    expect(res.usefulBytes).toBe(3_000_000);
    expect(res.usefulDurationMs).toBe(4000);
    expect(res.mbps).toBe(6);

    const allFailed: UploadSample[] = [
      { start: 1500, t: 2000, bytes: 1_000_000, ok: false },
      { start: 2500, t: 3000, bytes: 1_000_000, ok: false },
    ];
    const failedRes = calculateUploadMbps(allFailed, 0, 1000, false);
    expect(failedRes.mbps).toBeNull();
    expect(classifyUpload(failedRes, 15)).toBe('inconclusive');
  });

  test('amostra insuficiente resulta em inconclusivo', () => {
    const shortDl = windowedMbps(
      [
        { t: 1100, bytes: 2_000_000 },
        { t: 1350, bytes: 2_000_000 },
      ],
      0,
      1000,
      250,
      false,
      true,
    );
    expect(classifyDownload(shortDl, 50)).toBe('inconclusive');

    const oneUp = calculateUploadMbps([{ start: 2000, t: 3000, bytes: 1_000_000, ok: true }], 0, 1000, false);
    expect(classifyUpload(oneUp, 15)).toBe('inconclusive');

    const fastShortUp = calculateUploadMbps(
      [
        { start: 1000, t: 1200, bytes: 1_000_000, ok: true },
        { start: 1200, t: 1500, bytes: 1_000_000, ok: true },
      ],
      0,
      1000,
      false,
    );
    expect(classifyUpload(fastShortUp, 15)).toBe('inconclusive');

    expect(averageLatencyAfterFirst([12])).toBeNull();
  });

  test('números nunca são arredondados para cima', () => {
    expect(floorTenths(49.99)).toBe(49.9);
    expect(floorTenths(14.96)).toBe(14.9);

    // 49.99 Mbps -> 1_562_187.5 bytes por janela de 250 ms
    const dlChunks: DownloadChunk[] = [
      { t: 1100, bytes: 1_562_187.5 },
      { t: 1350, bytes: 1_562_187.5 },
      { t: 1600, bytes: 1_562_187.5 },
      { t: 1850, bytes: 1_562_187.5 },
      { t: 2100, bytes: 1_562_187.5 },
      { t: 2350, bytes: 1_562_187.5 },
      { t: 2600, bytes: 1_562_187.5 },
    ];
    const dl = windowedMbps(dlChunks, 0, 1000, 250, false, true);
    expect(dl.mbps).toBe(49.9);
    expect(classifyDownload(dl, 50)).toBe('poor');

    // 14.96 Mbps em 4000 ms úteis -> 7_480_000 bytes
    const up = calculateUploadMbps(
      [
        { start: 1000, t: 3000, bytes: 3_740_000, ok: true },
        { start: 3000, t: 5000, bytes: 3_740_000, ok: true },
      ],
      0,
      1000,
      false,
    );
    expect(up.mbps).toBe(14.9);
    expect(classifyUpload(up, 15)).toBe('poor');

    // Latência: descarta a 1ª (100 ms), média das 5 seguintes = 25.9 -> 25 (não 26)
    expect(averageLatencyAfterFirst([100, 25.9, 25.9, 25.9, 25.9, 25.9])).toBe(25);
  });

  test('4 fluxos paralelos a 15 Mbps agregados reais nunca resultam acima de 15', () => {
    // Cada fluxo envia 1 MB em 2133.333... ms (4 * 3.75 Mbps = 15 Mbps agregados)
    const blockMs = (1_000_000 * 8) / 3.75 / 1000;
    const samples: UploadSample[] = [];
    for (let stream = 0; stream < 4; stream++) {
      samples.push({ start: 0, t: blockMs, bytes: 1_000_000, ok: true });
      samples.push({ start: blockMs, t: blockMs * 2, bytes: 1_000_000, ok: true });
      samples.push({ start: blockMs * 2, t: blockMs * 3, bytes: 1_000_000, ok: true });
    }
    const res = calculateUploadMbps(samples, 0, 1000, false);
    expect(res.mbps).not.toBeNull();
    expect(res.mbps!).toBeLessThanOrEqual(15);
  });
});
