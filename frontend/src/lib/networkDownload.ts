import { type DownloadChunk, summarizeEdgeLatency, windowedMbps, type WindowedMbpsResult } from './networkMeasure';

const SPEED_CDN = 'https://speed.cloudflare.com';
const MAX_TOTAL_BYTES = 40_000_000;
export const EXTENDED_MAX_TOTAL_BYTES = 100_000_000;
export const EXTENDED_FAST_CAP_MS = 1000;
const WARMUP_MS = 500;
const BUCKET_MS = 250;
const USEFUL_WINDOW_MS = 3000;
const MAX_DURATION_MS = 8000;

type ConnectionLike = {
  saveData?: boolean;
  effectiveType?: string;
  type?: string;
};

type DownloadProfile = {
  streams: number;
  streamBytes: number;
  maxTotalBytes: number;
};

export function getConnection(): ConnectionLike | undefined {
  if (typeof navigator === 'undefined') return undefined;
  return (navigator as Navigator & { connection?: ConnectionLike }).connection;
}

export function canRunExtendedDownload(): boolean {
  const conn = getConnection();
  if (conn?.saveData) return false;
  if (conn?.effectiveType === 'slow-2g' || conn?.effectiveType === '2g' || conn?.effectiveType === '3g') return false;
  // Safari não oferece Network Information API. O teto e a primeira rodada limitam o gasto.
  return conn?.type !== 'cellular' && conn?.type !== 'none';
}

function getDownloadProfile(): DownloadProfile {
  const effectiveType = getConnection()?.effectiveType;
  if (effectiveType === 'slow-2g' || effectiveType === '2g') {
    return { streams: 2, streamBytes: 1_000_000, maxTotalBytes: 2_000_000 };
  }
  if (effectiveType === '3g') {
    return { streams: 2, streamBytes: 3_000_000, maxTotalBytes: 6_000_000 };
  }
  return { streams: 4, streamBytes: 2_500_000, maxTotalBytes: MAX_TOTAL_BYTES };
}

export async function measureEdgeLatency(
  samples: number = 7,
): Promise<{ rttMs: number; jitterMs: number }> {
  const rtts: number[] = [];
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), MAX_DURATION_MS);
  try {
    for (let i = 0; i < samples; i++) {
      const t = performance.now();
      const res = await fetch(`${SPEED_CDN}/__down?bytes=0&r=${Date.now()}-${i}-${Math.random()}`, {
        cache: 'no-store',
        signal: controller.signal,
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      await res.arrayBuffer();
      rtts.push(performance.now() - t);
    }
  } finally {
    window.clearTimeout(timer);
  }
  const summary = summarizeEdgeLatency(rtts);
  if (!summary) throw new Error('edge_latency_empty');
  return summary;
}

export async function measureDownload(
  profile: DownloadProfile = getDownloadProfile(),
): Promise<WindowedMbpsResult & { elapsedFromFirstByteMs: number }> {
  const { streams, streamBytes, maxTotalBytes } = profile;
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), MAX_DURATION_MS);
  const chunks: DownloadChunk[] = [];
  let firstByteAt: number | null = null;
  let lastByteAt: number | null = null;
  let totalBytes = 0;
  let capReached = false;

  const recordChunk = (len: number): boolean => {
    if (len <= 0) return false;
    const now = performance.now();
    if (firstByteAt === null) firstByteAt = now;
    lastByteAt = now;
    totalBytes += len;
    chunks.push({ t: now, bytes: len });
    const usefulElapsed = now - (firstByteAt + WARMUP_MS);
    if (totalBytes >= maxTotalBytes) {
      capReached = usefulElapsed < USEFUL_WINDOW_MS;
      controller.abort();
      return true;
    }
    if (usefulElapsed >= USEFUL_WINDOW_MS) {
      controller.abort();
      return true;
    }
    return false;
  };

  let requestedBytes = 0;
  const workers = Array.from({ length: streams }, async (_, idx) => {
    while (!controller.signal.aborted && requestedBytes < maxTotalBytes) {
      // Reserva síncrona compartilhada: os fluxos repostos nunca excedem o orçamento.
      const bytes = Math.min(streamBytes, maxTotalBytes - requestedBytes);
      requestedBytes += bytes;
      const res = await fetch(`${SPEED_CDN}/__down?bytes=${bytes}&r=${Date.now()}-${idx}-${Math.random()}`, {
        cache: 'no-store',
        signal: controller.signal,
      });
      if (!res.ok) throw new Error(`download_status_${res.status}`);
      const reader = res.body?.getReader();
      if (!reader) {
        const buf = await res.arrayBuffer();
        if (buf.byteLength === 0) throw new Error('download_empty');
        recordChunk(buf.byteLength);
        continue;
      }
      let received = 0;
      try {
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          received += value.byteLength;
          if (recordChunk(value.byteLength)) break;
        }
      } finally {
        await reader.cancel().catch(() => {});
        reader.releaseLock();
      }
      if (!received && !controller.signal.aborted) throw new Error('download_empty');
    }
  });
  try {
    await Promise.all(workers);
  } catch (err) {
    if ((err as Error)?.name !== 'AbortError' || totalBytes === 0) throw err;
  } finally {
    controller.abort();
    await Promise.allSettled(workers);
    window.clearTimeout(timer);
  }

  const elapsedFromFirstByteMs =
    firstByteAt !== null && lastByteAt !== null ? Math.max(0, lastByteAt - firstByteAt) : 0;
  return {
    ...windowedMbps(chunks, firstByteAt, WARMUP_MS, BUCKET_MS, capReached),
    elapsedFromFirstByteMs,
  };
}

