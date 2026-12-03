'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Loader2, RefreshCw, Wifi } from 'lucide-react';
import { post } from '@/lib/api';
import { useFeatures } from '@/lib/features';
import { classifyDownload, type DownloadChunk, windowedMbps, type WindowedMbpsResult } from '@/lib/networkMeasure';
import { Alert } from './ui';

export type NetworkTestStatus = 'idle' | 'running' | 'good' | 'poor' | 'inconclusive';

export type NetworkTestResult = {
  status: 'good' | 'poor' | 'inconclusive';
  mbps: number | null;
  rttMs: number | null;
  jitterMs: number | null;
  capReached?: boolean;
  reason?: string;
};

const SPEED_CDN = 'https://speed.cloudflare.com';
const MAX_TOTAL_BYTES = 40_000_000;
const EXTENDED_MAX_TOTAL_BYTES = 100_000_000;
const EXTENDED_FAST_CAP_MS = 1000;
const WARMUP_MS = 500;
const BUCKET_MS = 250;
const USEFUL_WINDOW_MS = 3000;
const MAX_DURATION_MS = 8000;
const CACHE_KEY = 'locaplay_network_test_v1';
const CACHE_TTL_MS = 10 * 60 * 1000;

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

function getConnection(): ConnectionLike | undefined {
  if (typeof navigator === 'undefined') return undefined;
  return (navigator as Navigator & { connection?: ConnectionLike }).connection;
}

function canRunExtendedDownload(): boolean {
  const conn = getConnection();
  if (!conn || conn.saveData) return false;
  if (typeof conn.type !== 'string') return false;
  return conn.type !== 'cellular' && conn.type !== 'none' && conn.type !== 'unknown';
}

function getDownloadProfile(): DownloadProfile {
  const effectiveType = getConnection()?.effectiveType;
  if (effectiveType === 'slow-2g' || effectiveType === '2g') {
    return { streams: 2, streamBytes: 1_000_000, maxTotalBytes: 2_000_000 };
  }
  if (effectiveType === '3g') {
    return { streams: 2, streamBytes: 3_000_000, maxTotalBytes: 6_000_000 };
  }
  return { streams: 4, streamBytes: 10_000_000, maxTotalBytes: MAX_TOTAL_BYTES };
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

async function measureDownload(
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

  const elapsedFromFirstByteMs =
    firstByteAt !== null && lastByteAt !== null ? Math.max(0, lastByteAt - firstByteAt) : 0;
  return {
    ...windowedMbps(chunks, firstByteAt, WARMUP_MS, BUCKET_MS, capReached),
    elapsedFromFirstByteMs,
  };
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
      let dl = await measureDownload();
      if (dl.capReached && dl.elapsedFromFirstByteMs < EXTENDED_FAST_CAP_MS && canRunExtendedDownload()) {
        try {
          const extended = await measureDownload({
            streams: 4,
            streamBytes: 25_000_000,
            maxTotalBytes: EXTENDED_MAX_TOTAL_BYTES,
          });
          if (extended.mbps !== null && classifyDownload(extended, minDownload) !== 'inconclusive') {
            dl = extended;
          }
        } catch {
          // Mantém o resultado da primeira rodada se a rodada estendida falhar.
        }
      }
      const classification = classifyDownload(dl, minDownload);
      if (classification === 'inconclusive' || dl.mbps === null) {
        next = {
          status: 'inconclusive',
          mbps: null,
          rttMs: null,
          jitterMs: null,
          reason: 'Não foi possível concluir a medição com segurança.',
        };
      } else {
        const downloadOk = classification === 'good';
        const latencyHigh = rttMs > maxRtt || jitterMs > maxJitter;
        next = {
          status: classification,
          mbps: dl.mbps,
          rttMs,
          jitterMs,
          capReached: dl.capReached,
          ...(downloadOk && latencyHigh
            ? { reason: 'Tempo de resposta do servidor ou variação acima do recomendado.' }
            : {}),
        };
      }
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
        ? { tone: 'amber', text: 'Download ok · tempo de resposta alto' }
        : { tone: 'green', text: 'Ótima para jogar' }
      : result?.status === 'poor'
        ? { tone: 'amber', text: 'Abaixo do recomendado' }
        : result?.status === 'inconclusive'
          ? { tone: 'amber', text: 'Teste inconclusivo' }
          : null;

  return (
    <div className="net-test">
      <div className="net-test-body" aria-live="polite">
        {pill && !busy && (
          <div className="net-test-head">
            <span className={`pill ${pill.tone}`}>{pill.text}</span>
          </div>
        )}
        {result && !busy && result.status !== 'inconclusive' && (
          <div className="net-test-metrics small">
            <div className="net-test-metric">
              <span className="muted">Download</span>
              <b>{result.capReached ? `mais de ${result.mbps} Mbps` : `${result.mbps} Mbps`}</b>
            </div>
            <div className="net-test-metric">
              <span className="muted">Tempo de resposta do servidor</span>
              <b>{result.rttMs} ms</b>
            </div>
            <div className="net-test-metric">
              <span className="muted">Variação</span>
              <b>{result.jitterMs} ms</b>
            </div>
          </div>
        )}
        {result && !busy && result.status !== 'inconclusive' && (
          <div className="net-test-note small dim">
            (mede um pedido HTTPS até a plataforma, não é o ping do medidor de velocidade)
          </div>
        )}
        {result && !busy && result.status !== 'inconclusive' && result.capReached && (
          <div className="net-test-note small dim">
            Em conexões muito rápidas o teste termina cedo para não gastar dados — o valor acima é apenas um piso.
          </div>
        )}
        {highLatency && !busy && (
          <div className="net-test-alert">
            <Alert inline kind="warn">
              Você pode jogar mesmo assim, mas o tempo de resposta do servidor ou a variação ficou acima do recomendado ({maxRtt} ms / {maxJitter} ms) — a qualidade pode ser afetada, com travamentos ou atraso nos comandos (essa medida inclui o servidor e a rota até ele). Para melhorar a conexão, use cabo de rede ou Wi-Fi 5 GHz perto do roteador e feche outros downloads.
            </Alert>
          </div>
        )}
        {result?.status === 'poor' && !busy && (
          <div className="net-test-alert">
            <Alert inline kind="warn">
              Você pode jogar mesmo assim: a velocidade de download ficou abaixo do recomendado ({minDownload} Mbps), então a qualidade pode ser afetada, com travamentos ou atraso nos comandos. Para melhorar a conexão, use cabo de rede ou Wi-Fi 5 GHz perto do roteador e feche outros downloads.
            </Alert>
          </div>
        )}
        {result?.status === 'inconclusive' && !busy && (
          <div className="net-test-alert">
            <Alert inline kind="warn">
              Não foi possível concluir o teste de conexão (isso não significa que sua internet esteja ruim). Você pode jogar mesmo assim, mas se a conexão estiver abaixo de {minDownload} Mbps ou instável, a qualidade pode ser afetada, com travamentos ou atraso nos comandos. Para melhorar a conexão, prefira cabo de rede ou Wi-Fi 5 GHz perto do roteador e feche outros downloads.
            </Alert>
          </div>
        )}
      </div>

      <div className="net-test-recs small dim">
        Valores recomendados (não impedem de jogar): {minDownload} Mbps de download · até {maxRtt} ms de tempo de resposta · até {maxJitter} ms de variação. Perda de pacotes: não medida pelo navegador nesta etapa.
      </div>

      <div className="net-test-actions">
        <button type="button" className="btn sm" onClick={() => void run()} disabled={busy}>
          {busy ? <Loader2 className="spin" size={15} aria-hidden /> : result ? <RefreshCw size={15} aria-hidden /> : <Wifi size={15} aria-hidden />}
          {busy ? 'Testando conexão…' : result ? 'Testar de novo' : 'Testar conexão'}
        </button>
      </div>
    </div>
  );
}
