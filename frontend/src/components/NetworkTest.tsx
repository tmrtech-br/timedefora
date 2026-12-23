'use client';
import { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, HelpCircle, Loader2, RefreshCw, Wifi } from 'lucide-react';
import { post } from '@/lib/api';
import { useFeatures } from '@/lib/features';
import { classifyDownload, summarizeEdgeLatency } from '@/lib/networkMeasure';
import { canRunExtendedDownload, getConnection, measureDownload, measureEdgeLatency, EXTENDED_FAST_CAP_MS, EXTENDED_MAX_TOTAL_BYTES } from '@/lib/networkDownload';
import { Alert } from './ui';

export type NetworkTestStatus = 'idle' | 'running' | 'good' | 'poor' | 'inconclusive';

export type NetworkTestResult = {
  status: 'good' | 'poor' | 'inconclusive';
  mbps: number | null;
  rttMs: number | null;
  jitterMs: number | null;
  platformRttMs?: number | null;
  capReached?: boolean;
  reason?: string;
};

const CACHE_KEY = 'locaplay_network_test_v3';
const CACHE_TTL_MS = 10 * 60 * 1000;

function readCachedResult(): NetworkTestResult | null {
  try {
    const raw = window.sessionStorage.getItem(CACHE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as { result?: NetworkTestResult; savedAt?: number };
    if (!parsed?.result || typeof parsed.savedAt !== 'number') return null;
    if (Date.now() - parsed.savedAt > CACHE_TTL_MS) return null;
    if (parsed.result.status === 'inconclusive' || parsed.result.rttMs === null) return null;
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

async function measurePlatformLatency(): Promise<number | null> {
  const rtts: number[] = [];
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 5000);
  try {
    for (let i = 0; i < 4; i++) {
      const t = performance.now();
      const res = await fetch(`/api/net/ping?t=${Date.now()}-${i}`, {
        cache: 'no-store',
        signal: controller.signal,
      });
      if (!res.ok) return null;
      rtts.push(performance.now() - t);
    }
  } catch {
    return null;
  } finally {
    window.clearTimeout(timer);
  }
  return summarizeEdgeLatency(rtts)?.rttMs ?? null;
}

function stageFailure(stage: string, err: unknown): string {
  const error = err as Error;
  const http = error?.message?.match(/^(?:HTTP |download_status_)([45]\d{2})$/);
  const detail = http ? `HTTP ${http[1]}. Tente novamente.`
    : error?.name === 'AbortError' ? 'tempo limite excedido. Tente novamente.'
    : 'não foi possível acessar o serviço de medição (rede ou bloqueio do navegador). Tente novamente.';
  return `${stage}: ${detail}`;
}

type Stage = 'latency' | 'download' | 'platform';

const STAGES: { id: Stage; label: string }[] = [
  { id: 'latency', label: 'Tempo de resposta' },
  { id: 'download', label: 'Download' },
  { id: 'platform', label: 'Até a plataforma' },
];

/** Destaque da janela do checkout: sinal animado durante a medição e o veredito em seguida. */
function NetHero({ status, stage, highLatency, children }: {
  status: NetworkTestStatus; stage: Stage; highLatency: boolean; children?: React.ReactNode;
}) {
  const running = status === 'running';
  const view = running ? { tone: 'run', Icon: Wifi, title: 'Testando sua conexão…' }
    : status === 'good' && !highLatency ? { tone: 'ok', Icon: CheckCircle2, title: 'Pronta para jogar' }
    : status === 'good' ? { tone: 'warn', Icon: AlertTriangle, title: 'Resposta acima do ideal' }
    : status === 'poor' ? { tone: 'warn', Icon: AlertTriangle, title: 'Download abaixo do ideal' }
    : status === 'inconclusive' ? { tone: 'warn', Icon: HelpCircle, title: 'Não deu para concluir' }
    : { tone: 'idle', Icon: Wifi, title: 'Vamos medir sua conexão' };
  const current = STAGES.findIndex((s) => s.id === stage);
  return (
    <div className="net-hero" data-tone={view.tone} data-running={running || undefined}>
      <div className="net-hero-signal" aria-hidden>
        <span className="net-hero-wave" /><span className="net-hero-wave" /><span className="net-hero-wave" />
        <span className="net-hero-core"><view.Icon size={30} strokeWidth={2.2} /></span>
      </div>
      <div className="net-hero-copy">
        <strong className="net-hero-title">{view.title}</strong>
        {running ? (
          <ol className="net-hero-steps" aria-label="Etapas do teste">
            {STAGES.map((s, i) => (
              <li key={s.id} data-state={i < current ? 'done' : i === current ? 'current' : 'todo'}
                aria-current={i === current ? 'step' : undefined}>{s.label}</li>
            ))}
          </ol>
        ) : children}
      </div>
    </div>
  );
}

export default function NetworkTest({
  autoRun = false,
  reservationId,
  source = 'waiting_room',
  variant = 'default',
  onStatusChange,
}: {
  autoRun?: boolean;
  reservationId?: string;
  source?: 'checkout' | 'waiting_room';
  /** `showcase`: versão da janela do checkout, com destaque visual; a lógica e os textos são os mesmos. */
  variant?: 'default' | 'showcase';
  onStatusChange?: (status: NetworkTestStatus, result?: NetworkTestResult | null) => void;
}) {
  const features = useFeatures();
  const minDownload = features?.min_download_mbps ?? 50;
  const maxRtt = features?.max_rtt_ms ?? 100;
  const maxJitter = features?.max_jitter_ms ?? 30;

  const [status, setStatus] = useState<NetworkTestStatus>('idle');
  const [result, setResult] = useState<NetworkTestResult | null>(null);
  const [saveWarning, setSaveWarning] = useState<string | null>(null);
  const [stage, setStage] = useState<Stage>('latency');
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
          reason: res.reason?.slice(0, 200) ?? null,
        });
      } catch {
        setSaveWarning('Envio do resultado: não foi possível salvar a referência para suporte. A medição continua válida e você pode jogar.');
      }
    },
    [reservationId, source],
  );

  const run = useCallback(async () => {
    setStatus('running');
    setStage('latency');
    setSaveWarning(null);
    onStatusRef.current?.('running', null);
    let next: NetworkTestResult;
    let rttMs: number | null = null;
    let jitterMs: number | null = null;
    let edgeReason: string | undefined;
    try {
      ({ rttMs, jitterMs } = await measureEdgeLatency());
    } catch (err) {
      edgeReason = stageFailure('Latência', err);
    }
    setStage('download');
    try {
      let dl = await measureDownload();
      if (dl.capReached && (dl.elapsedFromFirstByteMs < EXTENDED_FAST_CAP_MS || classifyDownload(dl, minDownload) === 'inconclusive') && canRunExtendedDownload()) {
        try {
          const extended = await measureDownload({
            streams: 4,
            streamBytes: 5_000_000,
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
      if (edgeReason) {
        next = {
          status: 'inconclusive',
          mbps: classification === 'inconclusive' ? null : dl.mbps,
          rttMs: null,
          jitterMs: null,
          capReached: classification === 'inconclusive' ? undefined : dl.capReached,
          reason: [
            edgeReason,
            classification === 'inconclusive' || dl.mbps === null
              ? 'Download: amostra insuficiente ou instável para medir com segurança. Tente novamente.'
              : undefined,
          ].filter(Boolean).join(' '),
        };
      } else if (classification === 'inconclusive' || dl.mbps === null) {
        next = {
          status: 'inconclusive',
          mbps: null,
          rttMs,
          jitterMs,
          reason: 'Download: amostra insuficiente ou instável para medir com segurança. Tente novamente.',
        };
      } else {
        const downloadOk = classification === 'good';
        const latencyHigh = (rttMs !== null && rttMs > maxRtt) || (jitterMs !== null && jitterMs > maxJitter);
        next = {
          status: classification,
          mbps: dl.mbps,
          rttMs,
          jitterMs,
          capReached: dl.capReached,
          reason: downloadOk && latencyHigh
            ? 'Tempo de resposta ou variação acima do recomendado.' : undefined,
        };
      }
    } catch (err) {
      next = {
        status: 'inconclusive',
        mbps: null,
        rttMs,
        jitterMs,
        reason: [edgeReason, stageFailure('Download', err)].filter(Boolean).join(' '),
      };
    }
    setStage('platform');
    next.platformRttMs = await measurePlatformLatency();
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

  const showcase = variant === 'showcase';
  const pillNode = pill && !busy ? <span className={`pill ${pill.tone}`}>{pill.text}</span> : null;
  const metricTone = (ok: boolean | null) => (ok === null ? undefined : ok ? 'ok' : 'warn');

  return (
    <div className={`net-test${showcase ? ' net-test-showcase' : ''}`}>
      <div className="net-test-body" aria-live="polite">
        {showcase ? (
          <NetHero status={status} stage={stage} highLatency={!!highLatency}>{pillNode}</NetHero>
        ) : pillNode && (
          <div className="net-test-head">{pillNode}</div>
        )}
        {result && !busy && (
          <div className="net-test-metrics small">
            <div className="net-test-metric" data-tone={metricTone(result.mbps === null ? null : result.mbps >= minDownload)}>
              <span className="muted">Download</span>
              <b>{result.mbps === null ? 'Não medido' : result.capReached ? `mais de ${result.mbps} Mbps` : `${result.mbps} Mbps`}</b>
            </div>
            <div className="net-test-metric" data-tone={metricTone(result.rttMs === null ? null : result.rttMs <= maxRtt)}>
              <span className="muted">Tempo de resposta</span>
              <b>{result.rttMs === null ? 'Não medido' : `${result.rttMs} ms`}</b>
            </div>
            <div className="net-test-metric" data-tone={metricTone(result.jitterMs === null ? null : result.jitterMs <= maxJitter)}>
              <span className="muted">Variação</span>
              <b>{result.jitterMs === null ? 'Não medido' : `${result.jitterMs} ms`}</b>
            </div>
          </div>
        )}
        {result && !busy && (
          <div className="net-test-note small dim">
            Tempo até a plataforma: {result.platformRttMs == null ? 'Não medido' : `${result.platformRttMs} ms`}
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
              Você pode jogar mesmo assim, mas o tempo de resposta ou a variação da sua conexão ficou acima do recomendado ({maxRtt} ms / {maxJitter} ms) — a qualidade pode ser afetada, com travamentos ou atraso nos comandos. Para melhorar a conexão, use cabo de rede ou Wi-Fi 5 GHz perto do roteador e feche outros downloads.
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
        {result?.status === 'inconclusive' && !busy && !showcase && (
          <div className="net-test-alert">
            <Alert inline kind="warn">
              Teste não concluído (isso não significa que sua internet esteja ruim): você pode jogar mesmo assim.
              {result.reason && <details className="net-test-detail"><summary>Ver detalhe</summary>{result.reason}</details>}
            </Alert>
          </div>
        )}
        {result?.status === 'inconclusive' && !busy && showcase && (
          <div className="net-test-alert">
            <Alert inline kind="warn">
              Não foi possível concluir o teste de conexão (isso não significa que sua internet esteja ruim). Você pode jogar mesmo assim. {result.reason}
            </Alert>
          </div>
        )}
        {result?.reason && result.status !== 'inconclusive' && !busy && (
          <div className="net-test-note small dim">{result.reason}</div>
        )}
        {saveWarning && !busy && <div className="net-test-note small dim">{saveWarning}</div>}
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
