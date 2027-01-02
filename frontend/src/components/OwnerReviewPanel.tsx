'use client';
import PixDialog from '@/components/owner/PixDialog';
import { useEffect, useRef, useState } from 'react';
import { CheckCircle2, CircleDashed, Download, Gauge, RefreshCw, Lock, Rocket, Send, ShieldCheck, Upload, Wifi, XCircle } from 'lucide-react';
import { CONSOLE_TESTS, ProgressModal } from '@/components/admin/ProgressModal';
import { BusyButton, BusyOverlay } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';
import { Alert, StatusPill } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { dateTime, duration, money } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { useFeatures } from '@/lib/features';
import ConsoleStateGuide, { useConsoleGuideAck } from '@/components/owner/ConsoleStateGuide';
import { cloudMissingBanner, type CloudBindingSummary } from '@/lib/ps5Cloud';
import { DataTable, useAction, useConfirm } from '@/components/admin/common';
import { ConnectionPendingNotice, type ConnectionSettings } from '@/components/owner/OwnerConnection';
import {
  averageLatencyAfterFirst,
  calculateUploadMbps,
  classifyDownload,
  classifyUpload,
  type DownloadChunk,
  floorTenths,
  type UploadSample,
  windowedMbps,
} from '@/lib/networkMeasure';

type Network = { download_mbps: number | null; upload_mbps: number | null; latency_ms: number | null; tested_at: string | null;
  min_download_mbps: number; min_upload_mbps: number; passed: boolean; expired?: boolean; max_age_days?: number };
type Detections = { missing: number; submitted: number; unsent: number; approved: number; total: number };
type Review = {
  status: 'draft' | 'submitted' | 'approved' | 'changes_pending' | 'rejected'; notes: string; submitted_at: string | null;
  reviewed_at: string | null; approved_at: string | null; is_published: boolean; agent_linked: boolean; in_use?: boolean;
  pending: { rate?: { rate_cents: number; rate_unit: string; min_minutes: number; max_minutes: number } };
  missing: string[]; pending_windows: { id: string; title: string; starts_at: string; ends_at: string }[];
  network?: Network; detections?: Detections;
  publication_games?: { offered_count: number; excluded_games: { game_id: string; title: string }[]; blocker?: string };
};
type HistoryRow = { code: string; status: string; mode: string; minutes: number; starts_at: string; ends_at: string; total_cents: number;
  game: string; player: string; seconds_used: number | null; end_reason: string | null; first_connected_at: string | null };
const STATUS: Record<string, string> = { draft: 'Rascunho', submitted: 'Em análise pela equipe', approved: 'Aprovado',
  changes_pending: 'Alterações não enviadas', rejected: 'Reprovado', in_progress: 'Em andamento' };
const RES_STATUS: Record<string, string> = { confirmed: 'Na fila', active: 'Jogando', completed: 'Concluída', no_show: 'Ausência',
  cancelled: 'Cancelada', needs_resolution: 'Em resolução', refunded: 'Reembolsada' };

type DiagState = { run: { id: string; status: string; results: { test_type: string; result: string; message: string; in_progress?: boolean; blocked_by?: string; metrics?: { close_warning?: boolean } | null }[]; error: string | null; finished_at: string | null; can_cancel?: boolean } | null;
  validation: { validated_at: string | null; video_validated_at: string | null; audio_validated_at: string | null; control_validated_at: string | null;
    heartbeat_validated_at: string | null; connection_status: string; method: string; network_route?: string } | null };
const TEST_LABEL: Record<string, string> = { discover: 'Encontrar o console', pair: 'Pareamento', psn_auth: 'Conta PSN', connection: 'Conexão',
  video_audio: 'Imagem e áudio', controls: 'Controles', heartbeat: 'Agente', latency: 'Latência' };
const RESULT_LABEL: Record<string, string> = { passed: '✓ Aprovado', failed: '✗ Falhou', inconclusive: '◌ Inconclusivo', not_available: '— Não se aplica' };
const HIDDEN_NA_OWNER_TESTS = new Set(['discover', 'pair', 'latency']);

/** Oculta no passo 9 os cards que sempre aparecem como "não se aplica", mantendo todas as verificações reais. */
export function visibleOwnerDiagnosticResults<T extends { test_type: string; result: string }>(results: T[]): T[] {
  return results.filter((t) => !(HIDDEN_NA_OWNER_TESTS.has(t.test_type) && t.result === 'not_available'));
}

/** Linha de apoio da etapa em execução. */
const TEST_SUPPORT: Record<string, string> = {
  connection: 'O agente usa a conta PSN vinculada para se conectar ao console.',
  video_audio: 'O sistema captura a imagem da tela e verifica o áudio.',
  controls: 'O sistema executa uma ação no console para verificar se o controle responde.',
};

/* ------------------------------------------------------------------ teste de internet */
const SPEED = 'https://speed.cloudflare.com';
const NET_WARMUP_MS = 1000;
const NET_BUCKET_MS = 250;
const NET_USEFUL_WINDOW_MS = 5000;
const NET_MAX_TOTAL_BYTES = 80_000_000;
const NET_MAX_DURATION_MS = 12_000;
const NET_STREAMS = 4;
const UPLOAD_BLOCK_BYTES = 1_000_000;
const RANDOM_CHUNK_MAX_BYTES = 65_536;

function createRandomUploadBlock(size: number = UPLOAD_BLOCK_BYTES): Uint8Array<ArrayBuffer> {
  const buffer = new ArrayBuffer(size);
  const block = new Uint8Array(buffer);
  for (let offset = 0; offset < size; offset += RANDOM_CHUNK_MAX_BYTES) {
    const len = Math.min(RANDOM_CHUNK_MAX_BYTES, size - offset);
    crypto.getRandomValues(block.subarray(offset, offset + len));
  }
  return block;
}

async function measureLatency(): Promise<number | null> {
  const samples: number[] = [];
  try {
    for (let i = 0; i < 6; i++) {
      const t = performance.now();
      const response = await fetch(`${SPEED}/__down?bytes=0&r=${Math.random()}`, { cache: 'no-store' });
      if (!response.ok) return null;
      samples.push(performance.now() - t);
    }
  } catch {
    return null;
  }
  return averageLatencyAfterFirst(samples);
}

async function measureDownload(minDownload: number, onProgress: (value: number) => void): Promise<number | null> {
  const streamBytes = NET_MAX_TOTAL_BYTES / NET_STREAMS;
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), NET_MAX_DURATION_MS);
  const chunks: DownloadChunk[] = [];
  let firstByteAt: number | null = null;
  let totalBytes = 0;
  let capReached = false;

  const recordChunk = (len: number): boolean => {
    if (len <= 0) return false;
    const now = performance.now();
    if (firstByteAt === null) firstByteAt = now;
    totalBytes += len;
    chunks.push({ t: now, bytes: len });
    const usefulElapsed = now - (firstByteAt + NET_WARMUP_MS);
    if (usefulElapsed > 0) {
      const partial = windowedMbps(chunks, firstByteAt, NET_WARMUP_MS, NET_BUCKET_MS, false, true);
      if (partial.mbps !== null) onProgress(partial.mbps);
    }
    if (totalBytes >= NET_MAX_TOTAL_BYTES) {
      capReached = usefulElapsed < NET_USEFUL_WINDOW_MS;
      controller.abort();
      return true;
    }
    if (usefulElapsed >= NET_USEFUL_WINDOW_MS) {
      controller.abort();
      return true;
    }
    return false;
  };

  try {
    await Promise.all(
      Array.from({ length: NET_STREAMS }, async () => {
        const response = await fetch(`${SPEED}/__down?bytes=${streamBytes}&r=${Math.random()}`, {
          cache: 'no-store',
          signal: controller.signal,
        });
        if (!response.ok) throw new Error('download_status');
        const reader = response.body?.getReader();
        if (!reader) {
          const buf = await response.arrayBuffer();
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
    if ((err as Error)?.name !== 'AbortError' || totalBytes === 0) return null;
  } finally {
    window.clearTimeout(timer);
  }

  const res = windowedMbps(chunks, firstByteAt, NET_WARMUP_MS, NET_BUCKET_MS, capReached, true);
  if (classifyDownload(res, minDownload) === 'inconclusive' || res.mbps === null) {
    return null;
  }
  return floorTenths(res.mbps);
}

async function measureUpload(minUpload: number, onProgress?: (value: number) => void): Promise<number | null> {
  const block = createRandomUploadBlock(UPLOAD_BLOCK_BYTES);
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), NET_MAX_DURATION_MS);
  const startedAt = performance.now();
  const warmupEnd = startedAt + NET_WARMUP_MS;
  const stopAt = warmupEnd + NET_USEFUL_WINDOW_MS;
  const samples: UploadSample[] = [];
  let totalOkBytes = 0;
  let capReached = false;

  try {
    await Promise.all(
      Array.from({ length: NET_STREAMS }, async () => {
        while (!controller.signal.aborted) {
          const before = performance.now();
          if (before >= stopAt || totalOkBytes >= NET_MAX_TOTAL_BYTES) {
            controller.abort();
            break;
          }
          try {
            const response = await fetch(`${SPEED}/__up?r=${Math.random()}`, {
              method: 'POST',
              body: block,
              cache: 'no-store',
              signal: controller.signal,
            });
            const now = performance.now();
            samples.push({ start: before, t: now, bytes: UPLOAD_BLOCK_BYTES, ok: response.ok });
            if (!response.ok) {
              break;
            }
            totalOkBytes += UPLOAD_BLOCK_BYTES;
            if (now > warmupEnd && onProgress) {
              const partial = calculateUploadMbps(samples, startedAt, NET_WARMUP_MS, false);
              if (partial.mbps !== null) onProgress(partial.mbps);
            }
            if (totalOkBytes >= NET_MAX_TOTAL_BYTES) {
              capReached = now - warmupEnd < NET_USEFUL_WINDOW_MS;
              controller.abort();
              break;
            }
            if (now >= stopAt) {
              controller.abort();
              break;
            }
          } catch {
            break;
          }
        }
      }),
    );
  } finally {
    window.clearTimeout(timer);
  }

  const res = calculateUploadMbps(samples, startedAt, NET_WARMUP_MS, capReached);
  if (classifyUpload(res, minUpload) === 'inconclusive' || res.mbps === null) {
    return null;
  }
  return floorTenths(res.mbps);
}

function Meter({ icon, label, value, unit, min, lowerIsBetter = false }: {
  icon: React.ReactNode; label: string; value: number | null; unit: string; min?: number; lowerIsBetter?: boolean;
}) {
  const ok = value == null || min == null ? null : lowerIsBetter ? value <= min : value >= min;
  const fill = value == null || min == null ? 0 : Math.min(100, lowerIsBetter ? (min / Math.max(value, 1)) * 60 : (value / (min * 2)) * 100);
  return <div className={`net-meter${ok === true ? ' ok' : ok === false ? ' low' : ''}`}>
    <span className="net-meter-icon">{icon}</span>
    <span className="net-meter-label">{label}</span>
    <strong>{value == null ? '—' : value.toFixed(value >= 100 ? 0 : 1).replace('.', ',')}<small> {unit}</small></strong>
    <span className="net-meter-bar"><i style={{ width: `${fill}%` }} /></span>
    {min != null && <small className="net-meter-min">{lowerIsBetter ? 'Ideal até' : 'Mínimo'} {min} {unit}</small>}
  </div>;
}

function NetworkTest({ consoleId, network, onSaved }: { consoleId: string; network?: Network; onSaved: () => void }) {
  const [phase, setPhase] = useState<'' | 'latency' | 'download' | 'upload' | 'saving'>('');
  const [live, setLive] = useState<{ download: number | null; upload: number | null; latency: number | null } | null>(null);
  const [inconclusive, setInconclusive] = useState(false);
  const [error, setError] = useState('');
  const shown = live ?? { download: network?.download_mbps ?? null, upload: network?.upload_mbps ?? null, latency: network?.latency_ms ?? null };
  const minDown = network?.min_download_mbps ?? 50;
  const minUp = network?.min_upload_mbps ?? 15;
  const passed = live ? (live.download ?? 0) >= minDown && (live.upload ?? 0) >= minUp : !!network?.passed;
  const tested = !!live || !!network?.tested_at;
  const expired = !live && !!network?.expired;
  const running = useRef(false);
  async function start() {
    if (running.current) return;
    running.current = true;
    setError('');
    setInconclusive(false);
    const result = { download: null as number | null, upload: null as number | null, latency: null as number | null };
    setLive({ ...result });
    try {
      setPhase('latency');
      result.latency = await measureLatency();
      if (result.latency === null) { setInconclusive(true); setLive(null); return; }
      setLive({ ...result });

      setPhase('download');
      result.download = await measureDownload(minDown, (v) => setLive({ ...result, download: v }));
      if (result.download === null) { setInconclusive(true); setLive(null); return; }
      setLive({ ...result });

      setPhase('upload');
      result.upload = await measureUpload(minUp, (v) => setLive({ ...result, upload: v }));
      if (result.upload === null) { setInconclusive(true); setLive(null); return; }
      setLive({ ...result });

      setPhase('saving');
      await post(`/owner/consoles/${consoleId}/network-test`, { download_mbps: result.download, upload_mbps: result.upload, latency_ms: result.latency });
      onSaved();
    } catch (e) {
      setLive(null);   // nada foi salvo: a tela volta a mostrar o último teste gravado
      setError(e instanceof Error && e.message !== 'Failed to fetch' ? e.message : 'Não foi possível salvar o teste de internet. Tente de novo.');
    } finally { running.current = false; setPhase(''); }
  }
  const PHASE: Record<string, string> = { latency: 'Medindo a resposta da rede…', download: 'Medindo o download…', upload: 'Medindo o upload…', saving: 'Salvando o resultado…' };
  return <section className={`owner-test-block net-test${phase ? ' running' : ''}`}>
    <header>
      <span className="owner-test-icon"><Wifi size={20} aria-hidden /></span>
      <div><h3>Internet do local do console</h3>
        <p>Faça o teste <b>conectado na mesma internet do console</b> (de preferência pelo cabo ou perto do roteador). Mínimo de {minDown} Mbps de
          download e {minUp} Mbps de upload: é o upload que leva a imagem do jogo até o jogador.</p></div>
      {!phase && (inconclusive
        ? <span className="pill amber">Resultado inconclusivo</span>
        : expired ? <span className="pill amber">Teste vencido</span>
          : tested && <span className={`pill ${passed ? 'green' : 'red'}`}>{passed ? 'Internet aprovada' : 'Internet abaixo do mínimo'}</span>)}
    </header>
    <div className="net-meters">
      <Meter icon={<Download size={17} aria-hidden />} label="Download" value={shown.download} unit="Mbps" min={minDown} />
      <Meter icon={<Upload size={17} aria-hidden />} label="Upload" value={shown.upload} unit="Mbps" min={minUp} />
      <Meter icon={<Gauge size={17} aria-hidden />} label="Resposta HTTP" value={shown.latency} unit="ms" min={60} lowerIsBetter />
    </div>
    {phase && <p className="small net-phase" role="status"><span className="net-dot" />{PHASE[phase]}</p>}
    {error && <Alert inline kind="error">{error}</Alert>}
    {!phase && inconclusive && <Alert inline kind="warn">Resultado inconclusivo: não foi possível concluir a medição com segurança (falha de rede ou amostra insuficiente). Nenhum valor foi salvo — teste novamente.</Alert>}
    {expired && !phase && !inconclusive && <Alert inline kind="warn">O teste de internet vale por {network?.max_age_days} dias e este venceu.
      Faça o teste de novo para poder publicar o console. Console já publicado continua no ar.</Alert>}
    {tested && !passed && !expired && !phase && !inconclusive && <Alert inline kind="warn">Com essa internet o jogador teria travamentos. Melhore a conexão (cabo de rede, plano com mais upload)
      e teste de novo: a publicação só é liberada com a internet aprovada.</Alert>}
    <div className="row">
      <button className="btn primary" disabled={!!phase} onClick={() => void start()}>
        <Gauge size={16} aria-hidden /> {phase ? 'Testando…' : tested ? 'Testar internet de novo' : 'Testar internet'}</button>
      {network?.tested_at && !live && <span className="small muted">Último teste em {dateTime(network.tested_at)}</span>}
    </div>
  </section>;
}

/* ------------------------------------------------------------------ testes do console */
/** Testes e diagnóstico do console (liberados depois da aprovação). A publicação só é liberada com todos aprovados. */
function Diagnostics({ consoleId, onValidated, hasPendingConnection = false, platformCode }: {
  consoleId: string; onValidated: () => void; hasPendingConnection?: boolean; platformCode?: string;
}) {
  // Card 504: o teste só libera depois de ler e confirmar como deixar o console (a mesma confirmação do Detectar jogo).
  const [understood, acknowledge] = useConsoleGuideAck(`/owner/consoles/${consoleId}`);
  const path = `/owner/consoles/${consoleId}/diagnostics`;
  const diag = useApi<DiagState>(path, 1500);
  const { run, msg, busy } = useAction();
  // O pedido aplica a conexão antes de enfileirar o teste: bloqueio nível 3 (card 506) até a resposta.
  const { isActing, act } = useActing();
  const starting = isActing('start');
  const d = diag.data;
  const activeRun = d?.run && ['queued', 'running', 'cancelling'].includes(d.run.status) ? d.run : null;
  const v = d?.validation;
  // A janela do teste acompanhado fica aberta com o resultado até a pessoa fechar.
  const [watched, setWatched] = useState<string>();
  useEffect(() => { if (activeRun?.id) setWatched(activeRun.id); }, [activeRun?.id]);
  const shown = activeRun ?? (d?.run && d.run.id === watched ? d.run : null);
  const tests = CONSOLE_TESTS.filter(([id]) => id !== 'psn_auth' || v?.network_route === 'internet_psn' || shown?.results.some((result) => result.test_type === id));
  const currentTest = tests.find(([id]) => !activeRun?.results.some((result) => result.test_type === id))?.[0];
  const outcome = activeRun ? 'running' as const : shown?.status === 'cancelled' ? 'cancelled' as const
    : shown?.status === 'failed' || shown?.error || shown?.results.some((result) => result.result === 'failed' && !result.blocked_by) ? 'failed' as const : 'passed' as const;
  const start = () => act('start', () => run(async () => { await post(path); await diag.reload(); }));
  // Só quando o console passa a ficar validado ou um diagnóstico termina (não a cada renderização).
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (v?.validated_at) onValidated(); }, [v?.validated_at, d?.run?.finished_at]);
  const results = visibleOwnerDiagnosticResults(d?.run && !activeRun ? d.run.results : []);
  return <section className="owner-test-block">
    <header>
      <span className="owner-test-icon"><ShieldCheck size={20} aria-hidden /></span>
      <div><h3>Conexão com o console</h3>
        <p>Deixe o console ligado (ou em repouso com Remote Play ativado) e a conta PSN conectada. O teste aplica a configuração, aguarda a
          conexão e confere imagem, áudio, controles e o agente. Pela PSN pode levar alguns minutos.</p></div>
      {v?.validated_at && !hasPendingConnection && <span className="pill green">Console aprovado</span>}
    </header>
    {msg}
    {v?.validated_at && (hasPendingConnection
      ? <Alert inline kind="warn">A validação de {dateTime(v.validated_at)} vale apenas para a configuração em uso. Clique em “Aplicar configuração e testar” para validar a nova configuração.</Alert>
      : <Alert inline kind="ok">Todos os testes aprovados em {dateTime(v.validated_at)}.</Alert>)}
    {results.length > 0 && <ul className="owner-test-grid">{results.map((t) => {
      const state = t.blocked_by ? 'skipped' : t.in_progress ? 'running' : t.result;
      return <li key={t.test_type} className={state}>
        {state === 'passed' ? <CheckCircle2 size={18} aria-hidden /> : state === 'failed' ? <XCircle size={18} aria-hidden /> : <CircleDashed size={18} aria-hidden />}
        <div><b>{TEST_LABEL[t.test_type] ?? t.test_type}</b>
          <span>{t.blocked_by ? 'Não executado' : t.in_progress ? 'Conexão ainda em tentativa' : t.result === 'passed' && t.metrics?.close_warning ? 'Aprovado com aviso' : RESULT_LABEL[t.result]?.replace(/^\S+\s/, '') ?? t.result}</span>
          {(t.result !== 'passed' || t.metrics?.close_warning) && t.message && <small>{t.message}</small>}</div>
      </li>;
    })}</ul>}
    {d?.run?.status === 'cancelled' && !activeRun && <p className="small muted" style={{ margin: 0 }}>Diagnóstico cancelado.</p>}
    {d?.run?.error && !activeRun && <Alert inline kind="error">{d.run.error}</Alert>}
    {platformCode?.toUpperCase() === 'PS5' && <p className="small muted" style={{ margin: 0 }}>
      Teste de controles com o PS5 ligado: deixe na tela inicial, selecione <b>Biblioteca de jogos</b> e não mexa no controle físico até terminar.</p>}
    <div className={`row launch-guide${understood ? ' done' : ''}`}>
      <span className="small" id="test-guide-note">{understood ? 'Confirmado: você sabe como deixar o console. Pode testar a conexão.'
        : <>Antes de testar, clique em <b>Como deixar seu console para o teste</b>, leia o passo a passo e confirme que entendeu.</>}</span>
      <ConsoleStateGuide label="Como deixar seu console para o teste" acknowledged={understood} onAcknowledge={acknowledge} platformCode={platformCode}
        intro="Para o teste de conexão, o console precisa estar em uma destas duas situações. Escolha uma e siga o passo a passo."
        confirmLabel="Entendi, testar a conexão" />
    </div>
    <div><BusyButton className="btn primary" busy={starting} busyLabel="Iniciando…" disabled={busy || !!activeRun || !understood} aria-describedby={understood ? undefined : 'test-guide-note'} onClick={() => void start()}><RefreshCw size={16} aria-hidden /> {activeRun ? 'Testando…' : v?.validated_at && !hasPendingConnection ? 'Testar de novo' : 'Aplicar configuração e testar'}</BusyButton></div>
    <BusyOverlay active={starting} level={3} title="Conectando console" stalledHref={null}
      message={v?.validated_at && !hasPendingConnection ? 'Iniciando o teste do console…' : 'Aplicando a configuração e iniciando o teste…'}
      stalledMessage="O pedido continua em andamento. Recarregue a página e confira o teste antes de tentar de novo." />
    {shown && <ProgressModal key={shown.id} outcome={outcome} psn={v?.network_route === 'internet_psn'}
      status={outcome === 'passed' ? 'Todos os testes terminaram.' : outcome === 'failed' ? 'Um teste falhou e os que dependem dele não rodaram.' : outcome === 'cancelled' ? 'O teste foi cancelado.'
        : shown.status === 'cancelling' ? 'Cancelando diagnóstico…' : shown.status === 'running'
          ? currentTest === 'connection' && v?.network_route === 'internet_psn' ? 'Aguardando a conexão com o console pela PSN. Isso pode levar alguns minutos.' : 'Executando diagnóstico…'
          : 'Na fila de diagnósticos.'}
      error={diag.error?.message ?? shown.error ?? undefined}
      tests={tests.map(([id, label]) => {
        const result = shown.results.find((item) => item.test_type === id);
        const running = !result && shown.status === 'running' && id === currentTest;
        const pill = result ? (result.blocked_by ? 'Não executado' : RESULT_LABEL[result.result]?.replace(/^\S+\s/, '') ?? result.result)
          : running ? 'Em execução' : activeRun ? 'Na fila' : 'Não executado';
        const kind = result ? (result.blocked_by ? 'skip' as const : result.result === 'passed' ? (result.metrics?.close_warning ? 'warn' as const : 'ok' as const)
          : result.result === 'failed' ? 'fail' as const : result.result === 'inconclusive' ? 'warn' as const : 'skip' as const)
          : running ? 'run' as const : activeRun ? 'wait' as const : 'skip' as const;
        return { id, label, pill, kind, detail: running ? TEST_SUPPORT[id] : result && !result.blocked_by && (result.result !== 'passed' || result.metrics?.close_warning) ? result.message : undefined };
      })}
      onClose={() => setWatched(undefined)}
      retryDisabled={busy || !understood}
      onRetry={() => void start()}
      onCancel={!activeRun || activeRun.can_cancel === false ? undefined : () => {
        if (busy || activeRun.status === 'cancelling') return;
        void run(async () => {
          await post(`${path}/${activeRun.id}/cancel`);
          await diag.reload();
        });
      }} />}
  </section>;
}

/* ------------------------------------------------------------------ publicação */
function PublishChecklist({ items }: { items: { label: string; ok: boolean; hint?: string }[] }) {
  return <ul className="publish-checklist">{items.map((item) => <li key={item.label} className={item.ok ? 'ok' : ''}>
    {item.ok ? <CheckCircle2 size={18} aria-hidden /> : <CircleDashed size={18} aria-hidden />}
    <div><b>{item.label}</b>{item.hint && !item.ok && <small>{item.hint}</small>}</div>
  </li>)}</ul>;
}

/** Situação da validação do console pela equipe + ações do proprietário + filas/sessões que o console teve. */
export default function OwnerReviewPanel({ consoleId, onChange, phase, onPublished, onGoToTest, onGoToConnection, cloudBinding, platformCode, test, onCloudProposed }: {
  consoleId: string; onChange: () => void; phase: 'review' | 'test' | 'publish'; onPublished?: () => void; onGoToTest?: () => void;
  onGoToConnection?: () => void; cloudBinding?: CloudBindingSummary | null; platformCode?: string;
  /** Na fase de testes, qual das duas abas está aberta (sem valor: as duas). */
  test?: 'internet' | 'console';
  /** O proprietário confirmou o vínculo Cloud num console aprovado: levar ao envio para análise. */
  onCloudProposed?: () => void;
}) {
  const psappLinkEnabled = useFeatures()?.psapp_link_enabled === true;
  const review = useApi<Review>(`/owner/consoles/${consoleId}/review`, phase === 'publish' ? 8000 : 15000);
  // Repasses são por Pix: conta bancária não libera a publicação (o servidor recusa com `pix_required`).
  const payout = useApi<{ kind: 'pix' | 'bank' }>(phase === 'publish' ? '/owner/payout-destination' : null, 15000);
  const hasPix = payout.data?.kind === 'pix';
  const stripe = useApi<{ enabled: boolean; status: string | null; required?: boolean }>(phase === 'publish' ? '/me/stripe-account' : null, 15000);
  const stripeOk = !stripe.data?.required || stripe.data.status === 'active';
  // A janela fica no painel: uma falha na atualização periódica não a fecha com o formulário preenchido.
  const [pixOpen, setPixOpen] = useState(false);
  const conn = useApi<{ current: ConnectionSettings | null; pending: ConnectionSettings | null }>(
    phase !== 'publish' ? `/owner/consoles/${consoleId}/connection-settings` : null, 15000);
  const { run, msg, busy } = useAction();
  const [waiting, setWaiting] = useState<{ message: string; seconds: number } | null>(null);
  // Qual botão gira (card 506); o `busy` segue travando todos.
  const [sending, setSending] = useState('');
  // Dois cliques no mesmo quadro chegam antes de o botão desabilitar: a trava síncrona segura o segundo (card 525).
  const locked = useRef(false);
  const marked = async (key: string, send: () => Promise<void>) => {
    if (locked.current) return;
    locked.current = true;
    setSending(key);
    try { await send(); } finally { locked.current = false; setSending(''); }
  };
  useEffect(() => {
    if (!waiting || waiting.seconds <= 0) return;
    const timer = setTimeout(() => setWaiting({ ...waiting, seconds: waiting.seconds - 1 }), 1000);
    return () => clearTimeout(timer);
  }, [waiting]);
  // "Tentar novamente" some ao ser clicado: o giro fica no "Publicar para aluguel".
  const publish = () => run(() => marked('publish', async () => {
    setWaiting(null);
    try {
      await post(`/owner/consoles/${consoleId}/publish`);
    } catch (error) {
      if (!(error instanceof ApiError) || error.code !== 'operation_busy') throw error;
      setWaiting({ message: error.message, seconds: Number(error.data.retry_after) || 10 });
      return;
    }
    onPublished?.();
  }));
  const [confirm, confirmDialog] = useConfirm();
  // Card 525: antes da primeira aprovação o servidor completa sozinho o vínculo Cloud do PS5 já escolhido.
  // Depois dela nada é gravado sem o clique do proprietário (gera nova análise da equipe).
  const [syncedCloud, setSyncedCloud] = useState<CloudBindingSummary>();
  const [checkingCloud, setCheckingCloud] = useState(false);
  const cloudSync = useRef<Promise<void> | null>(null);
  const syncCloud = () => cloudSync.current ??= (async () => {
    if (phase === 'test' || !cloudBinding) return;
    setCheckingCloud(true);
    try {
      const fresh = await post<CloudBindingSummary>(`/owner/consoles/${consoleId}/ps5-cloud-sync`);
      setSyncedCloud(fresh);
      if (fresh?.status && fresh.status !== cloudBinding.status) onChange();
    } catch { /* consulta indisponível: vale o estado gravado, e o aviso continua */ } finally { setCheckingCloud(false); }
  })().finally(() => { cloudSync.current = null; });
  useEffect(() => { void syncCloud(); }, [consoleId, !!cloudBinding]);   // eslint-disable-line react-hooks/exhaustive-deps
  const cloud = cloudBinding?.status === 'missing' && syncedCloud?.status ? syncedCloud : cloudBinding;
  const r = review.data;
  const confirmCloud = async () => {
    const action = 'Confirmar vínculo e ir para o envio';
    if (!await confirm({ title: 'Confirmar o vínculo Cloud do PS5?', confirm: action,
      message: 'Será usado o PS5 salvo na conexão. Como o console já foi aprovado, isso cria uma alteração: você precisa enviá-la para análise, e testes e publicação ficam indisponíveis até a equipe aprovar.' })) return;
    await run(() => marked('cloud', async () => {
      const fresh = await post<CloudBindingSummary>(`/owner/consoles/${consoleId}/ps5-cloud-sync`, { confirm: true });
      setSyncedCloud(fresh);
      if (fresh.status === 'missing') throw new Error('Não encontramos no PlayStation App um PS5 com o mesmo nome do salvo na conexão. Escolha o console em "Conexão e transmissão".');
      onCloudProposed?.();
    }));
  };
  const diag = useApi<DiagState>(phase !== 'review' && r?.approved_at ? `/owner/consoles/${consoleId}/diagnostics` : null, 15000);   // publicar exige testes ok
  const validated = !!diag.data?.validation?.validated_at;
  const pendingWindows = !!r?.pending_windows.length;
  const det = r?.detections;
  const detectionsApproved = (r?.publication_games?.offered_count ?? 0) > 0;
  const blocker = phase === 'publish' && r?.approved_at && !r.is_published ? r.publication_games?.blocker : undefined;
  const cloudBanner = phase === 'publish' && r?.approved_at && !r.is_published && psappLinkEnabled && cloud && !checkingCloud
    ? cloudMissingBanner(cloud, { scope: 'owner', psappLinkEnabled: true, method: diag.data?.validation?.method || 'remote_play_native' })
    : null;
  const cloudRequiredPending = Boolean(
    phase === 'publish' && psappLinkEnabled && cloud
    && cloud.status !== 'unsupported' && cloud.status !== 'active',
  );
  const cardStatus = r?.status === 'approved' && (!validated || !r.is_published) ? 'in_progress' : r?.status;
  const act = (key: string, path: string, ok: string) => run(() => marked(key, async () => { await post(`/owner/consoles/${consoleId}/${path}`); review.reload(); onChange(); }), ok);
  // AUD-016: com o teste vencido, quem sai do ar só volta depois de um novo teste.
  const expiredNotice = r?.network?.expired ? ' O teste de internet está vencido: para publicar de novo será preciso fazer um novo teste.' : '';
  const unpublish = async () => {
    if (expiredNotice && !await confirm({ title: 'Tirar do ar?', confirm: 'Tirar do ar',
      message: `O console sai do catálogo e não recebe novas reservas.${expiredNotice}` })) return;
    await act('unpublish', 'unpublish', 'Console fora do ar para novas reservas.');
  };
  // Card 518: publicado, o envio só aparecia depois de "Tirar do ar" e nada explicava isso.
  const sendAndUnpublish = async () => {
    const action = 'Tirar do ar e enviar para aprovação';
    if (!await confirm({ title: `${action}?`, confirm: action,
      message: 'O console sai do catálogo e não recebe novas reservas até a equipe aprovar e você publicar de novo. As reservas já pagas continuam valendo.' + expiredNotice })) return;
    await run(() => marked('unsent', async () => {
      // Envia antes de tirar do ar: se o envio for recusado, o console continua publicado.
      await post(`/owner/consoles/${consoleId}/launch-scripts/submit`);
      try {
        await post(`/owner/consoles/${consoleId}/unpublish`);
      } catch (error) {
        throw new Error(`O reconhecimento foi enviado, mas o console continua no ar: ${(error as Error).message} Use "Tirar do ar".`);
      } finally {
        review.reload(); onChange();
      }
    }), 'Reconhecimento enviado e console fora do ar. Quando a equipe aprovar, publique de novo.');
  };
  const canPublish = validated && !pendingWindows && detectionsApproved && !!r?.network?.passed && !cloudRequiredPending && hasPix && stripeOk;
  const title = phase === 'review' ? 'Envio para aprovação' : phase === 'test' ? 'Testes do console' : 'Publicação';
  const Icon = phase === 'review' ? Send : phase === 'test' ? ShieldCheck : Rocket;
  return <section className={`card stack owner-review-card phase-${phase}`} id="validacao">
    <div className="spread owner-review-head">
      <div className="row" style={{ gap: 12 }}><span className="owner-test-icon"><Icon size={20} aria-hidden /></span>
        <h2 style={{ margin: 0 }}>{title}</h2></div>
      <div className="row">
        {cardStatus && <StatusPill status={cardStatus} map={STATUS} />}
        <BusyButton className="btn sm" busy={sending === 'refresh'} busyLabel="Atualizando…" disabled={busy} onClick={() => void run(() => marked('refresh', async () => {
          await syncCloud();
          await Promise.all([review.reload(), diag.reload(), conn.reload(), payout.reload()]); onChange();
        }), 'Status atualizado.')}><RefreshCw size={14} aria-hidden /> Atualizar status</BusyButton>
      </div></div>
    {msg}{review.error && <Alert inline kind="error">{review.error.message}</Alert>}
    {checkingCloud && <p className="small muted" role="status" style={{ margin: 0 }}>Conferindo o vínculo Cloud do PS5…</p>}
    {confirmDialog}
    {r && <>
      {phase === 'publish' && r.approved_at && r.network?.expired && <Alert inline kind="warn">{r.is_published
        ? `Teste de internet vencido (vale por ${r.network.max_age_days} dias). O console continua publicado, mas para publicar de novo será preciso refazer o teste na aba Teste de internet.`
        : `Teste de internet vencido: ele vale por ${r.network.max_age_days} dias. Faça um novo teste na aba Teste de internet para publicar.`}</Alert>}
      {phase === 'publish' && r.is_published && r.in_use && <Alert inline kind="warn">Há sessão ou reserva ativa neste console. Espere terminar para tirar do ar.</Alert>}
      {phase === 'publish' && r.is_published && !!det?.unsent && <Alert inline kind="warn">
        <div className="stack" style={{ gap: 8 }}>
          <span>Você reconheceu jogos novos. Para a equipe aprovar, o console precisa sair do ar até a aprovação.</span>
          {!payout.loading && !payout.error && !hasPix && <span>Antes de enviar, cadastre sua chave Pix: os repasses são feitos por Pix.</span>}
          <div className="row">
            <BusyButton className="btn primary" busy={sending === 'unsent'} busyLabel="Enviando…" disabled={busy || !hasPix || r.in_use} onClick={() => void sendAndUnpublish()}>
              <Send size={16} aria-hidden /> Tirar do ar e enviar para aprovação</BusyButton>
            {!payout.loading && !payout.error && !hasPix && <button type="button" className="btn" onClick={() => setPixOpen(true)}>Cadastrar Pix</button>}
          </div>
        </div>
      </Alert>}
      {phase !== 'publish' && test !== 'internet' && conn.data?.pending && <ConnectionPendingNotice
        pending={conn.data.pending}
        current={conn.data.current}
        reviewStatus={r.status}
        onGoToTest={phase === 'review' ? onGoToTest : undefined}
      />}
      {phase === 'review' && r.status === 'submitted' && <p className="small muted" style={{ margin: 0 }}>O cadastro foi enviado. Os testes serão liberados após a aprovação da equipe.</p>}
      {phase === 'review' && r.status === 'approved' && <p className="small muted" style={{ margin: 0 }}>Cadastro aprovado. Abra a aba Teste de internet para validar o console.</p>}
      {phase === 'review' && ['draft', 'rejected', 'changes_pending'].includes(r.status) && r.missing.length === 0 &&
        <p className="small muted" style={{ margin: 0 }}>Tudo pronto. Confira o resumo abaixo e envie o cadastro para a equipe aprovar.</p>}
      {r.status === 'rejected' && <div className="owner-review-rejected" role="alert">
        <strong>Cadastro reprovado pela equipe{r.reviewed_at ? ` em ${dateTime(r.reviewed_at)}` : ''}</strong>
        <span className="owner-review-notes-label">Observações da equipe</span>
        <p>{r.notes || 'A equipe não registrou observações.'}</p>
        <small>Corrija o que foi apontado e clique em “Enviar para análise”.</small>
      </div>}
      {r.notes && !['rejected', 'approved'].includes(r.status) && <div className="owner-review-notes">
        <span className="owner-review-notes-label">Observações da equipe</span><p>{r.notes}</p></div>}
      {r.status === 'changes_pending' && <p className="small muted" style={{ margin: 0 }}>{pendingWindows
        ? 'O jogo já está vinculado. Clique em “Enviar para análise” para a equipe aprovar o período.'
        : 'Clique em “Enviar para análise” para a equipe validar as alterações.'}</p>}
      {r.status === 'submitted' && pendingWindows && <p className="small muted" style={{ margin: 0 }}>O jogo já está vinculado. Aguarde a aprovação do período pela equipe.</p>}
      {(r.pending.rate || r.pending_windows.length > 0) && <div className="small">
        <b>Aguardando validação:</b>
        <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
          {r.pending.rate && <li>Nova tarifa: {money(r.pending.rate.rate_cents)} por {r.pending.rate.rate_unit === 'hour' ? 'hora' : 'minuto'}
            ({r.pending.rate.min_minutes} a {r.pending.rate.max_minutes} min)</li>}
          {r.pending_windows.map((w) => <li key={w.id}>{w.title}: {dateTime(w.starts_at)} – {dateTime(w.ends_at)}</li>)}
        </ul></div>}
      {r.missing.length > 0 && ['draft', 'rejected', 'changes_pending'].includes(r.status) && <div className="owner-missing">
        <b>Pendências para enviar</b><ul>{r.missing.map((m) => <li key={m}>{m}</li>)}</ul></div>}
      {phase === 'publish' && r.approved_at && !r.is_published && det && <PublishChecklist items={[
        ...(psappLinkEnabled && cloud && cloud.status !== 'unsupported'
          ? [{ label: 'Vínculo Cloud do PS5 ativo', ok: cloud.status === 'active',
            hint: cloud.status === 'proposed'
              ? 'Vínculo Cloud enviado; aguarde a aprovação da equipe.'
              : cloud.status === 'approved_pending_apply'
                ? 'Vínculo Cloud aprovado; clique em "Aplicar configuração e testar" na aba Teste de conexão com o console.'
                : 'Confirme o vínculo Cloud do PS5 na aba Conexão e transmissão.' }]
          : []),
        { label: 'Períodos dos jogos aprovados', ok: !pendingWindows, hint: 'Aguarde a equipe aprovar o período do jogo.' },
        { label: 'Chave Pix cadastrada', ok: hasPix, hint: 'Os repasses são feitos por Pix.' },
        ...(stripe.data?.required ? [{ label: 'Conta Stripe ativa', ok: stripeOk, hint: 'Conclua ou regularize seu cadastro em Recebimentos.' }] : []),
        { label: 'Internet aprovada', ok: !!r.network?.passed,
          hint: r.network?.expired ? 'Teste vencido: faça um novo na aba Teste de internet.' : 'Faça o teste na aba Teste de internet.' },
        { label: 'Testes do console aprovados', ok: validated, hint: 'Rode os testes na aba Teste de conexão com o console.' },
        { label: 'Ao menos um jogo com reconhecimento aprovado', ok: detectionsApproved,
          hint: `(simulados dispensados) ${blocker ? 'Veja abaixo o que falta.' : 'Reconheça ao menos um jogo e envie para aprovação da equipe.'}` },
      ]} />}
      {pixOpen && <PixDialog onClose={() => setPixOpen(false)} onSaved={() => void payout.reload()} />}
      {payout.error && <Alert inline kind="error">{payout.error.message}</Alert>}
      {cloudBanner && (
        <Alert inline kind="warn">
          <div className="spread" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <span><b>{cloudBanner.title}:</b> {cloudBanner.text} Confirmar o vínculo cria uma alteração que você precisa enviar para análise da equipe.</span>
            {cloud?.status === 'missing' && onCloudProposed && <BusyButton className="btn sm primary" busy={sending === 'cloud'} busyLabel="Confirmando…" disabled={busy || checkingCloud}
              onClick={() => void confirmCloud()}>Usar o PS5 salvo na conexão</BusyButton>}
            {onGoToConnection && (
              <button type="button" className="btn sm primary" onClick={onGoToConnection}>
                {cloudBanner.actionLabel}
              </button>
            )}
          </div>
        </Alert>
      )}
      {blocker ? <Alert kind="warn">{blocker}</Alert> : !!r.publication_games?.excluded_games.length && <Alert kind="warn">
        Jogos ocultos ao cliente por falta de reconhecimento aprovado: {r.publication_games.excluded_games.map((g) => g.title).join(', ')}.
        {' '}Você pode publicar os demais jogos. Reservas existentes são mantidas.
      </Alert>}
      <div className="row">
        {phase !== 'test' && ['draft', 'rejected', 'changes_pending'].includes(r.status) && <BusyButton className="btn primary" busy={sending === 'submit'} busyLabel="Enviando…" disabled={busy || checkingCloud || r.missing.length > 0}
          onClick={() => act('submit', 'submit', 'Enviado para análise. A equipe foi avisada.')}><Send size={16} aria-hidden /> Enviar para análise</BusyButton>}
        {phase !== 'test' && r.status === 'submitted' && <BusyButton className="btn" busy={sending === 'withdraw'} busyLabel="Cancelando…" disabled={busy} onClick={() => act('withdraw', 'withdraw', 'Envio cancelado: você pode editar de novo.')}>Cancelar envio para editar</BusyButton>}
        {phase === 'publish' && r.approved_at && !r.is_published && det &&
          <BusyButton className="btn primary" busy={sending === 'recognition'} busyLabel="Enviando…" disabled={busy || !(hasPix && det.unsent > 0)}
            title={!det.unsent ? (det.missing === det.total ? 'Reconheça pelo menos um jogo antes de enviar.' : 'Nenhum reconhecimento novo para enviar.') : hasPix ? undefined : 'Cadastre sua chave Pix antes de enviar.'} onClick={() => act('recognition', 'launch-scripts/submit', 'Reconhecimento enviado. A equipe vai conferir os prints.')}>
            {hasPix && det.unsent > 0 ? <Send size={16} aria-hidden /> : <Lock size={16} aria-hidden />} Enviar reconhecimento para aprovação</BusyButton>}
        {phase === 'publish' && r.approved_at && !r.is_published && <BusyButton className="btn orange" busy={sending === 'publish'} busyLabel="Publicando…" disabled={busy || !canPublish}
          title={canPublish ? undefined : 'Conclua os itens da lista acima'}
          onClick={() => void publish()}>{canPublish ? <Rocket size={16} aria-hidden /> : <Lock size={16} aria-hidden />} Publicar para aluguel</BusyButton>}
        {phase === 'publish' && r.is_published && <BusyButton className="btn" busy={sending === 'unpublish'} busyLabel="Tirando do ar…" disabled={busy || r.in_use} onClick={() => void unpublish()}>Tirar do ar</BusyButton>}
      </div>
      {phase === 'publish' && !r.is_published && waiting && (
        <Alert inline kind="warn">
          <div className="spread" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <span>{waiting.message}</span>
            <button type="button" className="btn sm primary" disabled={busy || waiting.seconds > 0} onClick={() => void publish()}>
              {waiting.seconds > 0 ? `Tentar novamente em ${waiting.seconds} s` : 'Tentar novamente'}
            </button>
          </div>
        </Alert>
      )}
      {phase === 'publish' && r.approved_at && !r.is_published && !payout.loading && !payout.error && !hasPix && (
        <Alert inline kind="warn">
          <div className="spread" style={{ gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <span><b>Cadastre sua chave Pix para publicar.</b> Os repasses são feitos por Pix{payout.data?.kind === 'bank' ? '; a conta bancária cadastrada não libera a publicação' : ''}.</span>
            <button type="button" className="btn sm primary" onClick={() => setPixOpen(true)}>Cadastrar Pix</button>
          </div>
        </Alert>
      )}
      {phase === 'test' && r.approved_at && <>
        {test !== 'console' && <NetworkTest consoleId={consoleId} network={r.network} onSaved={() => { review.reload(); onChange(); }} />}
        {test !== 'internet' && <Diagnostics key={consoleId} consoleId={consoleId} platformCode={platformCode} hasPendingConnection={!!conn.data?.pending}
          onValidated={() => { review.reload(); diag.reload(); conn.reload(); onChange(); }} />}
      </>}
    </>}
  </section>;
}

export function OwnerConsoleHistory({ consoleId }: { consoleId: string }) {
  const history = useApi<HistoryRow[]>(`/owner/consoles/${consoleId}/history`);
  return <details className="card"><summary>Filas e sessões deste console</summary>
    <DataTable limit={8} rows={history.data} error={history.error?.message} empty="Este console ainda não teve reservas."
      cols={[['Reserva', (h) => h.code], ['Jogo', (h) => h.game], ['Jogador', (h) => h.player], ['Início', (h) => dateTime(h.starts_at)],
        ['Tempo', (h) => `${h.minutes} min${h.seconds_used ? ` (usou ${duration(h.seconds_used)})` : ''}`],
        ['Situação', (h) => RES_STATUS[h.status] ?? h.status], ['Valor', (h) => money(h.total_cents)]]} />
  </details>;
}
