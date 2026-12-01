'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Loader2, RefreshCw, Wifi } from 'lucide-react';
import { post } from '@/lib/api';
import { useFeatures } from '@/lib/features';
import { Alert } from './ui';

export type NetworkTestStatus = 'idle' | 'running' | 'good' | 'poor' | 'inconclusive';

export type NetworkTestResult = {
  status: 'good' | 'poor' | 'inconclusive';
  mbps: number | null;
  rttMs: number | null;
  jitterMs: number | null;
  reason?: string;
};

const SPEED_CDN = 'https://speed.cloudflare.com';
const MAX_TOTAL_BYTES = 20_000_000;
const MIN_SAMPLE_BYTES = 1024;
const MIN_SAMPLE_MS = 100;
const WARMUP_MS = 500;
const SUFFICIENT_POST_WARMUP_MS = 1000;
const SUFFICIENT_POST_WARMUP_BYTES = 500_000;
const MAX_DURATION_MS = 3500;
const CACHE_KEY = 'locaplay_network_test_v1';
const CACHE_TTL_MS = 10 * 60 * 1000;

type ConnectionLike = {
  saveData?: boolean;
  effectiveType?: string;
};

function getConnection(): ConnectionLike | undefined {
  if (typeof navigator === 'undefined') return undefined;
  return (navigator as Navigator & { connection?: ConnectionLike }).connection;
}

function getDownloadProfile(): { streams: number; streamBytes: number; maxTotalBytes: number } {
  const effectiveType = getConnection()?.effectiveType;
  if (effectiveType === 'slow-2g' || effectiveType === '2g') {
    return { streams: 2, streamBytes: 1_000_000, maxTotalBytes: 2_000_000 };
  }
  if (effectiveType === '3g') {
    return { streams: 2, streamBytes: 3_000_000, maxTotalBytes: 6_000_000 };
  }
  return { streams: 4, streamBytes: 5_000_000, maxTotalBytes: MAX_TOTAL_BYTES };
}

function readCachedResult(): NetworkTestResult | null {
  try {
    const raw = window.sessionStorage.getItem(CACHE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { result?: NetworkTestResult; savedAt?: number };
    if (!parsed?.result || typeof parsed.savedAt !== 'number') return null;
    if (Date.now() - parsed.savedAt > CACHE_TTL_MS) return null;
    return parsed.result;
  } catch {
    return null;
  }
}

function writeCachedResult(result: NetworkTestResult): void {
  try {
    window.sessionStorage.setItem(CACHE_KEY, JSON.stringify({ result, savedAt: Date.now() }));
  } catch {
    // sessionStorage pode estar indisponível em modo privado/restrito.
  }
}

const toMbps = (bytes: number, ms: number) => (bytes * 8) / (Math.max(ms, 1) / 1000) / 1e6;

async function measureLatency(): Promise<{ rttMs: number; jitterMs: number }> {
  const rtts: number[] = [];
  for (let i = 0; i < 6; i++) {
    const t = performance.now();
    const res = await fetch(`/api/net/ping?t=${Date.now()}-${i}`, { cache: 'no-store' });
    if (!res.ok) throw new Error('ping_failed');
    rtts.push(performance.now() - t);
  }
  rtts.shift(); // descarta o primeiro (abertura de conexão)
  const avg = rtts.reduce((a, b) => a + b, 0) / rtts.length;
  const jitter = rtts.slice(1).reduce((a, v, i) => a + Math.abs(v - rtts[i]), 0) / Math.max(1, rtts.length - 1);
  return { rttMs: Math.round(avg), jitterMs: Math.round(jitter) };
}

async function measureDownload(): Promise<number> {
  const { streams, streamBytes, maxTotalBytes } = getDownloadProfile();
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), MAX_DURATION_MS);
  const startedAt = performance.now();
  let totalBytes = 0;
  let postWarmupBytes = 0;
  let warmupEndAt: number | null = null;

  const recordChunk = (len: number): boolean => {
    totalBytes += len;
    const now = performance.now();
    if (now - startedAt >= WARMUP_MS) {
      if (warmupEndAt === null) warmupEndAt = now;
      postWarmupBytes += len;
    }
    const sufficientSample =
      warmupEndAt !== null &&
      now - warmupEndAt >= SUFFICIENT_POST_WARMUP_MS &&
      postWarmupBytes >= SUFFICIENT_POST_WARMUP_BYTES;
    if (totalBytes >= maxTotalBytes || sufficientSample) {
      controller.abort();
      return true;
    }
    return false;
  };

  try {
    await Promise.all(
      Array.from({ length: streams }, async (_, idx) => {
        const res = await fetch(`${SPEED_CDN}/__down?bytes=${streamBytes}&r=${Date.now()}-${idx}-${Math.random()}`, {
          cache: 'no-store',
          signal: controller.signal,
        });
        if (!res.ok) throw new Error('download_status');
        const reader = res.body?.getReader();
        if (!reader) {
          const buf = await res.arrayBuffer();
          recordChunk(buf.byteLength);
          return;
        }
        try {
          for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            if (recordChunk(value.byteLength)) break;
          }
        } catch (err) {
          if ((err as Error)?.name !== 'AbortError') throw err;
        }
      }),
    );
  } catch (err) {
    if ((err as Error)?.name !== 'AbortError' || totalBytes === 0) throw err;
  } finally {
    window.clearTimeout(timer);
  }

  const finishedAt = performance.now();
  const totalElapsed = finishedAt - startedAt;
  if (totalBytes < MIN_SAMPLE_BYTES || totalElapsed < MIN_SAMPLE_MS) {
    throw new Error('sample_too_short');
  }
  if (postWarmupBytes >= MIN_SAMPLE_BYTES && warmupEndAt !== null && finishedAt - warmupEndAt >= MIN_SAMPLE_MS) {
    return Math.round(toMbps(postWarmupBytes, finishedAt - warmupEndAt) * 10) / 10;
  }
  return Math.round(toMbps(totalBytes, totalElapsed) * 10) / 10;
}

export default function NetworkTest({
  autoRun = false,
  reservationId,
  source = 'waiting_room',
  onStatusChange,
}: {
  autoRun?: boolean;
  reservationId?: string;
  source?: 'checkout' | 'waiting_room';
  onStatusChange?: (status: NetworkTestStatus, result?: NetworkTestResult | null) => void;
}) {
  const features = useFeatures();
  const minDownload = features?.min_download_mbps ?? 50;
  const maxRtt = features?.max_rtt_ms ?? 100;
  const maxJitter = features?.max_jitter_ms ?? 30;

  const [status, setStatus] = useState<NetworkTestStatus>('idle');
  const [result, setResult] = useState<NetworkTestResult | null>(null);
  const autoStarted = useRef(false);
  const onStatusRef = useRef(onStatusChange);
  onStatusRef.current = onStatusChange;

  const persist = useCallback(
    async (res: NetworkTestResult) => {
      if (!reservationId) return;
      try {
        await post(`/reservations/${reservationId}/network-test`, {
          status: res.status,
          download_mbps: res.mbps,
          rtt_ms: res.rttMs,
          jitter_ms: res.jitterMs,
          source,
          reason: res.reason ?? null,
        });
      } catch {
        // Falha ao salvar referência para suporte não deve bloquear o usuário.
      }
    },
    [reservationId, source],
  );

  const run = useCallback(async () => {
    setStatus('running');
    onStatusRef.current?.('running', null);
    let next: NetworkTestResult;
    try {
      const { rttMs, jitterMs } = await measureLatency();
      const mbps = await measureDownload();
      const downloadOk = mbps >= minDownload;
      const latencyHigh = rttMs > maxRtt || jitterMs > maxJitter;
      next = {
        status: downloadOk ? 'good' : 'poor',
        mbps,
        rttMs,
        jitterMs,
        ...(downloadOk && latencyHigh
          ? { reason: 'Latência ou variação acima do recomendado (medida inclui o servidor).' }
          : {}),
      };
    } catch {
      next = {
        status: 'inconclusive',
        mbps: null,
        rttMs: null,
        jitterMs: null,
        reason: 'Não foi possível concluir a medição com segurança.',
      };
    }
    writeCachedResult(next);
    setResult(next);
    setStatus(next.status);
    onStatusRef.current?.(next.status, next);
    void persist(next);
  }, [maxJitter, maxRtt, minDownload, persist]);

  useEffect(() => {
    if (!autoRun || autoStarted.current) return;
    autoStarted.current = true;
    const cached = readCachedResult();
    if (cached) {
      setResult(cached);
      setStatus(cached.status);
      onStatusRef.current?.(cached.status, cached);
      void persist(cached);
      return;
    }
    if (getConnection()?.saveData) return;
    void run();
  }, [autoRun, persist, run]);

  const busy = status === 'running';
  const highLatency =
    result?.status === 'good' &&
    ((result.rttMs !== null && result.rttMs > maxRtt) || (result.jitterMs !== null && result.jitterMs > maxJitter));

  const pill =
    result?.status === 'good'
      ? highLatency
        ? { tone: 'amber', text: 'Download ok · latência alta' }
        : { tone: 'green', text: 'Ótima para jogar' }
      : result?.status === 'poor'
        ? { tone: 'amber', text: 'Abaixo do recomendado' }
        : result?.status === 'inconclusive'
          ? { tone: 'amber', text: 'Teste inconclusivo' }
          : null;

  return (
    <div className="stack" style={{ gap: 8 }}>
      <div className="row" style={{ alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <button type="button" className="btn sm" onClick={() => void run()} disabled={busy}>
          {busy ? <Loader2 className="spin" size={15} aria-hidden /> : result ? <RefreshCw size={15} aria-hidden /> : <Wifi size={15} aria-hidden />}
          {busy ? 'Testando conexão…' : result ? 'Testar de novo' : 'Testar conexão'}
        </button>
        {pill && !busy && <span className={`pill ${pill.tone}`}>{pill.text}</span>}
      </div>

      <div className="small" aria-live="polite">
        {result && !busy && result.status !== 'inconclusive' && (
          <div>
            Download <b>{result.mbps} Mbps</b> · Latência <b>{result.rttMs} ms</b> · Variação <b>{result.jitterMs} ms</b>
          </div>
        )}
        {highLatency && !busy && (
          <div style={{ marginTop: 6 }}>
            <Alert inline kind="warn">
              Você pode jogar mesmo assim, mas a latência ou variação ficou acima do recomendado ({maxRtt} ms / {maxJitter} ms) — a qualidade pode ser afetada, com travamentos ou atraso nos comandos (essa medida inclui o servidor e a rota até ele). Para melhorar a conexão, use cabo de rede ou Wi-Fi 5 GHz perto do roteador e feche outros downloads.
            </Alert>
          </div>
        )}
        {result?.status === 'poor' && !busy && (
          <div style={{ marginTop: 6 }}>
            <Alert inline kind="warn">
              Você pode jogar mesmo assim: a velocidade de download ficou abaixo do recomendado ({minDownload} Mbps), então a qualidade pode ser afetada, com travamentos ou atraso nos comandos. Para melhorar a conexão, use cabo de rede ou Wi-Fi 5 GHz perto do roteador e feche outros downloads.
            </Alert>
          </div>
        )}
        {result?.status === 'inconclusive' && !busy && (
          <div style={{ marginTop: 6 }}>
            <Alert inline kind="warn">
              Não foi possível concluir o teste de conexão (isso não significa que sua internet esteja ruim). Você pode jogar mesmo assim, mas se a conexão estiver abaixo de {minDownload} Mbps ou instável, a qualidade pode ser afetada, com travamentos ou atraso nos comandos. Para melhorar a conexão, prefira cabo de rede ou Wi-Fi 5 GHz perto do roteador e feche outros downloads.
            </Alert>
          </div>
        )}
        <div className="dim" style={{ marginTop: 4 }}>
          Valores recomendados (não impedem de jogar): {minDownload} Mbps de download · até {maxRtt} ms de latência · até {maxJitter} ms de variação. Perda de pacotes: não medida pelo navegador nesta etapa.
        </div>
      </div>
    </div>
  );
}
