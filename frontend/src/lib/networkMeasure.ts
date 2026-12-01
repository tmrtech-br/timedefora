/**
 * Funções puras para cálculo e classificação da medição de download.
 * Não acessa DOM, fetch ou APIs de navegador.
 *
 * Casos de conferência manual (`windowedMbps` / `classifyDownload`, `minDownload = 50`):
 * 1. Relógio fraco (< 3 janelas e < 1500 ms, sem `capReached`):
 *    chunks = [{ t: 600, bytes: 1_000_000 }, { t: 900, bytes: 1_000_000 }, { t: 1150, bytes: 1_000_000 }],
 *    firstByteAt = 100, capReached = false
 *    -> { mbps: 32, windowCount: 2, usefulDurationMs: 550, windowMbps: [32, 32], capReached: false } -> 'inconclusive'
 * 2. Conexão rápida com `capReached` (>= 1 janela completa e mediana >= minDownload):
 *    chunks = [{ t: 650, bytes: 11_156_250 }, { t: 900, bytes: 11_156_250 }],
 *    firstByteAt = 100, capReached = true
 *    -> { mbps: 357, windowCount: 1, usefulDurationMs: 300, windowMbps: [357], capReached: true } -> 'good'
 * 3. Conexão lenta confiável (>= 3 janelas, >= 1500 ms, variação baixa, mediana < minDownload):
 *    chunks de 375_000 bytes em t = 500, 750, 1000, 1250, 1500, 1750, 2000,
 *    firstByteAt = 0, capReached = false
 *    -> { mbps: 12, windowCount: 6, usefulDurationMs: 1500, windowMbps: [12, 12, 12, 12, 12, 12], capReached: false } -> 'poor'
 * 4. Variação alta (> metade das janelas difere da mediana por fator > 3):
 *    windowMbps = [1, 1, 50, 50, 2000, 2000] (mediana 50; 4 de 6 janelas com razão >= 40),
 *    windowCount = 6, usefulDurationMs = 1500, capReached = false
 *    -> 'inconclusive'
 * 5. Sem bytes:
 *    chunks = [], firstByteAt = null, capReached = false
 *    -> { mbps: null, windowCount: 0, usefulDurationMs: 0, windowMbps: [], capReached: false } -> 'inconclusive'
 */

export type DownloadChunk = {
  /** Instante de recebimento do chunk em milissegundos (ex.: performance.now()). */
  t: number;
  /** Quantidade de bytes recebidos neste chunk. */
  bytes: number;
};

export type WindowedMbpsResult = {
  /** Mediana das janelas completas em Mbps (arredondada a 0,1), ou null se não houver janela completa. */
  mbps: number | null;
  /** Quantidade de janelas completas de `bucketMs` após o aquecimento. */
  windowCount: number;
  /** Duração útil observada após o término do aquecimento, em ms. */
  usefulDurationMs: number;
  /** Taxa em Mbps de cada janela completa, na ordem cronológica. */
  windowMbps: number[];
  /** Indica se o limite de bytes foi atingido antes de completar a janela útil alvo. */
  capReached: boolean;
};

export type DownloadClassification = 'good' | 'poor' | 'inconclusive';

const DEFAULT_WARMUP_MS = 500;
const DEFAULT_BUCKET_MS = 250;
const MIN_COMPLETE_WINDOWS = 3;
const MIN_USEFUL_DURATION_MS = 1500;
const MAX_WINDOW_RATIO = 3;

function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  if (sorted.length % 2 === 1) return sorted[mid];
  return (sorted[mid - 1] + sorted[mid]) / 2;
}

/**
 * Descarta o aquecimento a partir do primeiro byte recebido (`firstByteAt`),
 * agrupa os bytes pós-aquecimento em janelas fixas de `bucketMs` (padrão 250 ms)
 * e retorna a mediana das janelas completas em Mbps junto com a contagem de janelas.
 */
export function windowedMbps(
  chunks: DownloadChunk[],
  firstByteAt: number | null,
  warmupMs: number = DEFAULT_WARMUP_MS,
  bucketMs: number = DEFAULT_BUCKET_MS,
  capReached: boolean = false,
): WindowedMbpsResult {
  const reachedCap = Boolean(capReached);
  if (
    firstByteAt === null ||
    !Number.isFinite(firstByteAt) ||
    !Number.isFinite(warmupMs) ||
    !Number.isFinite(bucketMs) ||
    warmupMs < 0 ||
    bucketMs <= 0 ||
    chunks.length === 0
  ) {
    return { mbps: null, windowCount: 0, usefulDurationMs: 0, windowMbps: [], capReached: reachedCap };
  }

  const warmupEnd = firstByteAt + warmupMs;
  let maxT = warmupEnd;
  const bucketBytes = new Map<number, number>();
  let hasPostWarmup = false;

  for (const chunk of chunks) {
    if (!Number.isFinite(chunk.t) || !Number.isFinite(chunk.bytes) || chunk.bytes <= 0) {
      continue;
    }
    if (chunk.t < warmupEnd) {
      continue;
    }
    hasPostWarmup = true;
    if (chunk.t > maxT) maxT = chunk.t;
    const idx = Math.floor((chunk.t - warmupEnd) / bucketMs);
    bucketBytes.set(idx, (bucketBytes.get(idx) ?? 0) + chunk.bytes);
  }

  if (!hasPostWarmup) {
    return { mbps: null, windowCount: 0, usefulDurationMs: 0, windowMbps: [], capReached: reachedCap };
  }

  const usefulDurationMs = Math.max(0, maxT - warmupEnd);
  const completeWindows = Math.floor(usefulDurationMs / bucketMs);
  if (completeWindows <= 0) {
    return { mbps: null, windowCount: 0, usefulDurationMs, windowMbps: [], capReached: reachedCap };
  }

  const windowMbps: number[] = [];
  const secondsPerBucket = bucketMs / 1000;
  for (let i = 0; i < completeWindows; i++) {
    const bytes = bucketBytes.get(i) ?? 0;
    windowMbps.push((bytes * 8) / secondsPerBucket / 1e6);
  }

  const med = median(windowMbps);
  return {
    mbps: Math.round(med * 10) / 10,
    windowCount: windowMbps.length,
    usefulDurationMs,
    windowMbps,
    capReached: reachedCap,
  };
}

/**
 * Classifica o download como 'good', 'poor' ou 'inconclusive'.
 * Assimetria: 'good' aceita >= 1 janela completa quando `capReached` e mediana >= `minDownload`;
 * sem `capReached` e para qualquer 'poor', exige medição confiável (>= 3 janelas, >= 1500 ms, variação baixa).
 */
export function classifyDownload(
  result: WindowedMbpsResult,
  minDownload: number,
): DownloadClassification {
  if (
    result.mbps === null ||
    !Number.isFinite(result.mbps) ||
    result.windowCount < 1 ||
    result.windowMbps.length < 1
  ) {
    return 'inconclusive';
  }

  const med = median(result.windowMbps);
  if (!Number.isFinite(med) || med <= 0) {
    return 'inconclusive';
  }

  if (result.capReached && result.mbps >= minDownload) {
    return 'good';
  }

  if (
    result.windowCount < MIN_COMPLETE_WINDOWS ||
    result.usefulDurationMs < MIN_USEFUL_DURATION_MS ||
    result.windowMbps.length < MIN_COMPLETE_WINDOWS
  ) {
    return 'inconclusive';
  }

  // Variação alta: mais da metade das janelas difere da mediana por fator > 3.
  let highVariationCount = 0;
  for (const w of result.windowMbps) {
    const ratio = w <= 0 ? Infinity : Math.max(w / med, med / w);
    if (ratio > MAX_WINDOW_RATIO) {
      highVariationCount += 1;
    }
  }
  if (highVariationCount > result.windowMbps.length / 2) {
    return 'inconclusive';
  }

  return result.mbps >= minDownload ? 'good' : 'poor';
}
