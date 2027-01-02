'use client';
import Link from 'next/link';
import { withDiagnosticQuery } from '@/lib/diagnostic-query';
import NotFoundView from '@/components/NotFoundView';
import ControllerNotice from '@/components/ControllerNotice';
import { useParams, useRouter } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';
import { BadgePercent, CalendarClock, Clock3, Gamepad2, Hash, Keyboard, MonitorPlay, Ticket, Volume2, Wallet } from 'lucide-react';
import detailStyles from '@/components/ReservationDetails.module.css';
import ReservationDetails from '@/components/ReservationDetails';
import PreparationLoading from '@/components/PreparationLoading';
import { useConfirm } from '@/components/admin/common';
import InputTester from '@/components/InputTester';
import RecoveryPanel from '@/components/RecoveryPanel';
import CancelSummary from '@/components/CancelSummary';
import RefundList from '@/components/RefundList';
import { cancelAmounts, type RefundQuote } from '@/lib/refunds';
import NetworkTest from '@/components/NetworkTest';
import type { PublicStreamChannel } from '@/components/PublicStream';
import SpectatorVideo, { type SpectatorHandle, type SpectatorState } from '@/components/SpectatorVideo';
import { useFeatures } from '@/lib/features';
import QueueList from '@/components/QueueList';
import StatusPanel from '@/components/StatusPanel';
import RequireAuth from '@/components/RequireAuth';
import { Alert, ErrorBox, Field, PageHeader, Skeleton, StatusPill, ModalShell } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { nextPollMs } from '@/lib/pollBackoff';
import { useApi, useServerClock } from '@/lib/hooks';
import { CANCEL_REQUEST_STATUS, RESERVATION_STATUS, dateTime, duration, minutesLabel, money, moneyWithCents, shortRange, time } from '@/lib/format';
import type { Reservation } from '@/lib/types';
import { BusyButton, BusyOverlay } from '@/components/busy/Busy';

type Room = Reservation & { seconds_to_start: number; can_join: boolean; allocation_policy: string;
  spectator?: SpectatorState;
  can_request_cancellation?: boolean; refund_min_minutes?: number; within_withdrawal_window?: boolean;
  refund_quote?: RefundQuote;
  console_ready?: boolean; contract_ends_at?: string; preparation?: { status: string; message: string; issue?: string | null; previous_issue?: string | null; occupied?: boolean; deadline_at?: string | null; retry_at?: string | null; ends_before_release?: boolean; stage?: string | null };
  recovery?: { minutes: number; refund_cents: number } | null };

/** Card 500 (L5): no celular começa recolhido; o conteúdo continua montado (o teste de conexão roda sozinho). */
function Collapsible({ title, children }: { title: string; children: React.ReactNode }) {
  const [open, setOpen] = useState(true);
  useEffect(() => { setOpen(!window.matchMedia('(max-width: 760px)').matches); }, []);
  return <details className="waiting-collapse" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
    <summary><h2>{title}</h2></summary>
    <div className="stack">{children}</div>
  </details>;
}

function Room() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [pollMs, setPollMs] = useState(2500);
  const { data: r, error, reload } = useApi<Room>(`/reservations/${id}/waiting-room`, pollMs);
  useEffect(() => { setPollMs((ms) => nextPollMs(ms, 2500, error ? error.status : null)); }, [error]);
  const now = useServerClock(r?.server_time);
  const [device, setDevice] = useState<'keyboard_mouse' | 'gamepad'>('gamepad');
  const spectator = useRef<SpectatorHandle>(null);
  const features = useFeatures();
  const kbAllowed = features?.keyboard_mouse_enabled !== false;
  const [audioOk, setAudioOk] = useState(false);
  const [err, setErr] = useState('');
  const [reason, setReason] = useState('');
  const [requestKind, setRequestKind] = useState<'cancellation' | 'withdrawal'>('cancellation');
  const [msg, setMsg] = useState('');
  const [joining, setJoining] = useState(false);
  const [savingBroadcast, setSavingBroadcast] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [cancelError, setCancelError] = useState('');
  const [asking, setAsking] = useState(false);
  const [understood, setUnderstood] = useState(false);
  useEffect(() => { if (!kbAllowed && device === 'keyboard_mouse') setDevice('gamepad'); }, [kbAllowed, device]);
  const ended = r && !r.recovery && ['completed', 'no_show', 'cancelled', 'expired', 'needs_resolution', 'refunded'].includes(r.status);
  const publicStreamsEnabled = features?.public_streams_enabled !== false;
  const { data: game } = useApi<{ public_stream: PublicStreamChannel }>(
    r?.game.slug && !ended && publicStreamsEnabled ? `/catalog/games/${r.game.slug}` : null,
    10000,
  );
  const publicStream = publicStreamsEnabled ? (game?.public_stream ?? null) : null;
  const [liveReservationId, setLiveReservationId] = useState<string | null>(null);
  const endedWhileOpen = ended && r.id === liveReservationId && r.preparation?.status !== 'failed';
  useEffect(() => { if (r && !ended) setLiveReservationId(r.id); }, [r, ended]);
  useEffect(() => { if (endedWhileOpen && r) router.replace(`/sessoes?encerrada=${r.id}`); }, [endedWhileOpen, r, router]);
  if (error && 'status' in error && error.status === 404) return <NotFoundView />;
  // Card 500 (E1): tela de erro só sem dados; com dados, mantém tudo e avisa em linha.
  if (error && !r) return <ErrorBox error={error} onRetry={reload} />;
  // Card 506: fora dos ramos e sempre na mesma posição, para não desmontar antes do mínimo de 500 ms.
  const loading = <BusyOverlay active={!r} level={2} backOnCancel title="Sua reserva" message="Carregando os dados da reserva…" />;
  if (!r) return <>{loading}<Skeleton h={300} /></>;
  // Retenção é definitiva: com parte retida, o botão só libera depois do "Entendi".
  const quote = r.refund_quote;
  const retained = quote?.automatic ? quote.retained_cents : 0;
  const amounts = cancelAmounts(r);
  const isWithdrawal = requestKind === 'withdrawal';
  const showQuote = !!quote && (quote.automatic || !isWithdrawal);
  async function cancel() {
    if (cancelling) return;
    setAsking(false);
    setCancelling(true);
    setCancelError('');
    try {
      const res = await post<{ message: string }>(`/reservations/${id}/cancel`, {
        reason: reason.trim(), request_kind: requestKind, expected_refund_cents: quote?.automatic ? quote.refund_cents : undefined,
        obligation_id: quote?.retry_obligation_id || undefined,
      });
      setMsg(res.message);
      reload();
    } catch (e) {
      setCancelError(e instanceof ApiError ? e.message : 'Não foi possível registrar a solicitação.');
      reload();   // o valor mostrado pode ter mudado
    } finally {
      setCancelling(false);
    }
  }
  const canRequest = Boolean(r.can_request_cancellation ?? (r.status === 'confirmed' && !r.cancellation_request));
  const askTitle = quote?.automatic ? 'Cancelar a reserva?' : isWithdrawal ? 'Solicitar direito de arrependimento (CDC)?' : 'Solicitar cancelamento?';
  const confirmation = asking && <ModalShell title={askTitle} onClose={() => setAsking(false)} allowEscape showCloseButton={false}>
    <div className="stack">
      {quote && <CancelSummary reservation={r} />}
      <p style={{ margin: 0 }}>{showQuote
        ? <>Reserva <b>{r.code}</b>. {quote.message}{quote.refund_cents > 0 && ' A devolução vai pelo mesmo meio usado na compra, em até 5 dias úteis, sem desconto de taxa.'}</>
        : isWithdrawal
          ? <>Seu pedido de arrependimento (art. 49 do CDC) referente à reserva <b>{r.code}</b> será registrado para análise sem exigência de justificativa.</>
          : <>A equipe receberá seu pedido de cancelamento referente à reserva <b>{r.code}</b>.</>}</p>
      {!quote?.automatic && <p style={{ margin: 0 }}>A análise leva até 5 dias úteis. Até a resposta, nenhum valor é devolvido.</p>}
      {retained > 0 && <p style={{ margin: 0 }}>O valor retido não volta, mesmo que outra pessoa use o horário.</p>}
      {retained > 0 && amounts && <label className="row" style={{ alignItems: 'flex-start', flexWrap: 'nowrap', minHeight: 44 }}>
        <input type="checkbox" checked={understood} onChange={(e) => setUnderstood(e.target.checked)} />
        <span>Entendi que recebo {moneyWithCents(amounts.back)} e perco {moneyWithCents(amounts.kept)}.</span>
      </label>}
      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button type="button" className="btn" data-autofocus onClick={() => setAsking(false)}>Manter minha reserva</button>
        <button type="button" className="btn danger" disabled={retained > 0 && !understood} onClick={cancel}>
          {retained > 0 && amounts?.back ? `Cancelar e receber ${moneyWithCents(amounts.back)}`
            : quote?.automatic ? 'Confirmar cancelamento' : isWithdrawal ? 'Registrar arrependimento' : 'Solicitar cancelamento'}
        </button>
      </div>
    </div>
  </ModalShell>;
  const cancelSection = (canRequest || !!r.cancellation_request || !!msg) ? (
    <div className="waiting-cancel-footer">
      {canRequest && (
        <details className="waiting-cancel">
        <summary>Cancelar reserva ou pedir arrependimento (CDC)</summary>
        <div className="stack">
          <div className="row" role="radiogroup" aria-label="Tipo de solicitação">
            <button type="button" className={`btn sm ${requestKind === 'cancellation' ? 'primary' : ''}`} role="radio"
              aria-checked={requestKind === 'cancellation'} onClick={() => setRequestKind('cancellation')}>
              Cancelar reserva
            </button>
            <button type="button" className={`btn sm ${requestKind === 'withdrawal' ? 'primary' : ''}`} role="radio"
              aria-checked={requestKind === 'withdrawal'} onClick={() => setRequestKind('withdrawal')}>
              Direito de arrependimento (art. 49 CDC)
            </button>
          </div>
          {showQuote && <>
            <Alert inline kind={quote.retained_cents || !quote.automatic ? 'warn' : 'info'}>{quote.message}</Alert>
          </>}
          {quote && <CancelSummary reservation={r} />}
          <p className="small muted" style={{ margin: 0 }}>
            {requestKind === 'withdrawal'
              ? 'O direito de arrependimento (art. 49 do CDC, em até 7 dias) não exige justificativa nem é negado automaticamente por proximidade ou início da sessão.'
              : `Antes do início há devolução automática: integral em até 7 dias da compra ou com pelo menos ${r.refund_min_minutes ?? 120} minutos de antecedência; fora disso, parcial. Depois do início não há devolução automática, e esquecer o horário ou não comparecer não dá direito a devolução.`}
          </p>
          <Field
            label={requestKind === 'withdrawal' ? 'Observação (opcional)' : 'Motivo do cancelamento'}
            hint={requestKind === 'withdrawal' ? 'Opcional para o direito de arrependimento.' : 'Informe pelo menos três caracteres.'}
          >
            <input maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
          </Field>
          {cancelError && <Alert inline kind="error">{cancelError}</Alert>}
          <BusyButton className="btn danger" busy={cancelling} busyLabel="Enviando…" disabled={cancelling || (requestKind === 'cancellation' && reason.trim().length < 3)} onClick={() => { setUnderstood(false); setAsking(true); }}>
            {requestKind === 'withdrawal' ? 'Registrar arrependimento (CDC)' : 'Solicitar cancelamento'}
          </BusyButton>
        </div>
        </details>
      )}
      {r.cancellation_request && (
        <p>
          {r.cancellation_request.request_kind === 'withdrawal' ? 'Pedido de arrependimento (CDC)' : 'Solicitação de cancelamento'}:{' '}
          <b>{CANCEL_REQUEST_STATUS[r.cancellation_request.status] || r.cancellation_request.status}</b>{' '}
          {r.cancellation_request.decision_notes}
        </p>
      )}
      {msg && <Alert inline kind="ok">{msg}</Alert>}
    </div>
  ) : null;
  if (ended && !endedWhileOpen) return <>{loading}<div className="stack">
    <PageHeader title="Detalhes da reserva" subtitle={`${r.game.title} · ${r.console_name} · reserva ${r.code}`}><StatusPill status={r.status} map={RESERVATION_STATUS} /></PageHeader>
    {r.preparation?.message && <Alert inline kind="warn">{r.preparation.message}</Alert>}
    {(r.resolution_notes || r.cancel_reason) && <StatusPanel kind="warn" title={r.status === 'needs_resolution' ? 'Em análise pela equipe' : 'Motivo do encerramento'}>
      <p>{r.resolution_notes || r.cancel_reason}</p>
    </StatusPanel>}
    <ReservationDetails reservation={r} />
    {r.cancellation_request && <StatusPanel kind="info" title={`${r.cancellation_request.request_kind === 'withdrawal' ? 'Pedido de arrependimento (CDC)' : 'Solicitação de cancelamento'}: ${CANCEL_REQUEST_STATUS[r.cancellation_request.status] || r.cancellation_request.status}`}>
      {r.cancellation_request.decision_notes && <p>{r.cancellation_request.decision_notes}</p>}
    </StatusPanel>}
    {canRequest && <section className="card small">{cancelSection}</section>}
    <RefundList reservationId={r.id} />
    {confirmation}
    <div className="row"><Link className="btn" href="/sessoes">Voltar para sessões</Link><Link className="btn" href="/sessoes/historico">Histórico de sessões</Link>
      <Link className="btn primary" href={`/jogos/${r.game.slug}`}>{r.status === 'completed' ? 'Jogar de novo' : 'Reservar de novo'}</Link></div>
  </div></>;
  const startIn = (new Date(r.starts_at).getTime() - now()) / 1000;
  // O botão só libera com o console PRONTO (acordado e jogo aberto), informado pelo servidor; até lá a tela
  // mostra o andamento da preparação e o tempo do cliente ainda não começou.
  const preparingConsole = r.status === 'confirmed' && startIn <= 0 && !r.console_ready;
  const prepRemaining = r.preparation?.deadline_at ? (new Date(r.preparation.deadline_at).getTime() - now()) / 1000 : null;
  const prepExpired = preparingConsole && prepRemaining !== null && prepRemaining <= 0;
  const prepMessage = r.preparation?.message ?? '';
  const prepBlocked = r.preparation?.status === 'blocked';
  const previousIssue = !prepBlocked && r.preparation?.status === 'pending' && r.preparation?.stage !== 'media_video'
    ? r.preparation?.previous_issue : null;
  const retryAtMs = r.preparation?.retry_at ? Date.parse(r.preparation.retry_at) : NaN;
  const deadlineAtMs = r.preparation?.deadline_at ? Date.parse(r.preparation.deadline_at) : NaN;
  const hasAutoRetry = prepBlocked && Number.isFinite(retryAtMs) && Number.isFinite(deadlineAtMs) && retryAtMs < deadlineAtMs;
  const retrySeconds = hasAutoRetry ? Math.max(0, Math.ceil((retryAtMs - now()) / 1000)) : null;
  const retryText = retrySeconds === null
    ? null
    : retrySeconds > 0
      ? `Nova tentativa automática em ${retrySeconds} s`
      : 'Tentando novamente...';
  const pauseUntil = prepBlocked && Number.isFinite(retryAtMs) && retryAtMs > now() ? time(r.preparation!.retry_at!) : null;
  const pauseButton = pauseUntil ? `Pausa de segurança até ${pauseUntil}` : (retryText ?? 'Preparação pausada');
  const prepLabel = prepBlocked ? (retryText ?? 'Preparação pausada') : /PSN não encontrou o PS4/i.test(prepMessage)
    ? 'A PSN ainda não encontrou o console'
    : /conectando ao console|aguardando a imagem|conexão.*console/i.test(prepMessage)
    ? 'Conectando ao console pelo Remote Play'
    : /já aberto|jogo aberto; aguardando/i.test(prepMessage) ? 'Conferindo a imagem do jogo'
      : r.preparation?.status === 'waiting' ? 'Aguardando a preparação do console' : 'Preparando o jogo no console';
  const canJoin = ['confirmed', 'active'].includes(r.status) && startIn <= 0 && !!r.console_ready
    && new Date(r.ends_at).getTime() > now();
  async function join() {
    if (joining || savingBroadcast) return;
    spectator.current?.stop(); // close private media before preparation/join starts
    setErr(''); setJoining(true);
    try {
      const j = await post<{ session_id: string; input_token: string; connection_id: string }>(`/reservations/${id}/join`, { input_device: device });
      try { sessionStorage.setItem(`lp_input_${j.session_id}`, j.input_token); sessionStorage.setItem(`lp_conn_${j.session_id}`, j.connection_id); } catch { /* armazenamento indisponível */ }
      router.push(withDiagnosticQuery(`/jogar/${j.session_id}`, window.location.search));
    } catch (e) { setErr(e instanceof ApiError ? e.message : 'Erro ao entrar.'); reload(); }
    finally { setJoining(false); }
  }
  async function testAudio() {
    let ctx: AudioContext | null = null;
    try {
      const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!Ctx) { setAudioOk(false); return; }
      ctx = new Ctx();
      if (ctx.state === 'suspended') await ctx.resume();
      if (ctx.state !== 'running') {
        setAudioOk(false);
        await ctx.close().catch(() => {});
        return;
      }
      const o = ctx.createOscillator();
      o.frequency.value = 440;
      o.connect(ctx.destination);
      o.start();
      const activeCtx = ctx;
      setTimeout(() => {
        try { o.stop(); } catch { /* oscilador já parado */ }
        setAudioOk(activeCtx.state === 'running');
        void activeCtx.close().catch(() => {});
      }, 400);
    } catch {
      setAudioOk(false);
      if (ctx) void ctx.close().catch(() => {});
    }
  }
  const policyLines = r.allocation_policy
    ? r.allocation_policy.replace(/([.!?])\s+/g, '$1\n').split(/\n+/).map((s) => s.trim()).filter(Boolean)
    : [];
  return (
    <>
    {loading}
    <div className="stack">
      <BusyOverlay active={joining} level={2} title="Abrindo a sessão" message="Entrando na sessão…" />
      <BusyOverlay active={cancelling} level={2} title="Sua reserva" message="Enviando o pedido de cancelamento…" />
      <PageHeader title="Sala de espera" subtitle={`${r.game.title} · ${r.console_name} · reserva ${r.code}`}><StatusPill status={r.status} map={RESERVATION_STATUS} /></PageHeader>
      {error && (pollMs
        ? <Alert inline kind="warn">Reconectando… os dados podem estar desatualizados.</Alert>
        : <Alert inline kind="error">Não foi possível atualizar esta reserva: {error.message}{' '}
          <button type="button" className="btn sm" onClick={reload}>Tentar de novo</button></Alert>)}
      {r.resolution_notes && <Alert inline kind="warn">{r.resolution_notes}</Alert>}
      {r.preparation?.status === 'failed' && r.preparation.message && <Alert inline kind="warn">{r.preparation.message}</Alert>}
      {r.recovery && <RecoveryPanel reservationId={r.id} gameTitle={r.game.title} totalMinutes={r.minutes} paidCents={r.total_cents} />}
      {/* Card 510: só enquanto o tempo contratado não conta (antes do horário ou console em preparo). */}
      <ControllerNotice key={r.id} controlsLink={features?.controls_menu_enabled === true}
        open={Boolean(features) && kbAllowed && r.status === 'confirmed' && !r.recovery && !prepExpired && (startIn > 0 || !r.console_ready)} />
      <div className="waiting-grid">
        <div className="waiting-col">
        <section className="card waiting-card-countdown">
          {['confirmed', 'active'].includes(r.status) ? (startIn > 0 ? <>
            <p className="muted">{r.mode === 'queue' ? 'Início estimado em' : 'Começa em'}</p>
            <div className="countdown" aria-live="polite">{duration(startIn)}</div>
            <p>{shortRange(r.starts_at, r.ends_at)} · {minutesLabel(r.minutes)}</p>
            {r.status === 'confirmed' && !r.console_ready && r.preparation?.occupied && <Alert inline kind="info">O console está em uso até sua vez.</Alert>}
            {r.status === 'confirmed' && !r.console_ready && r.preparation?.issue && !r.preparation.occupied && <>
              <Alert inline kind="warn">{r.preparation.issue}</Alert>
              <p className="small muted">Precisa de ajuda? <Link href="/suporte">Fale com o suporte</Link>.</p>
            </>}
            {r.status === 'confirmed' && !r.console_ready && !r.preparation?.occupied && previousIssue && <Alert inline kind="warn">{previousIssue}</Alert>}
            {startIn <= 300 && <Alert inline kind="info">Sua vez está chegando! Prepare controle ou teclado/mouse e verifique sua conexão.</Alert>}
          </> : prepExpired ? <>
            <Alert inline kind="warn">O prazo para preparar o console terminou. Seus minutos de jogo não começaram. Você já pode sair da sala.</Alert>
            <div className="row" style={{ justifyContent: 'center', marginTop: 14 }}>
              <Link className="btn" href="/sessoes">Voltar para sessões</Link>
              <Link className="btn" href="/suporte">Abrir suporte</Link>
            </div>
          </> : preparingConsole ? <>
            {r.preparation?.issue && !prepBlocked ? <Alert inline kind="warn">{r.preparation.issue}</Alert> :
              <p className="muted" role="status">{prepBlocked && prepMessage ? prepMessage : prepLabel}</p>}
            {r.preparation?.issue && !prepBlocked && <p className="small muted">Precisa de ajuda? <Link href="/suporte">Fale com o suporte</Link>.</p>}
            {previousIssue && <Alert inline kind="warn">{previousIssue}</Alert>}
            {prepBlocked && r.preparation?.ends_before_release && <Alert inline kind="warn">Sua reserva termina antes da liberação. Seu tempo não foi consumido; a equipe vai remarcar ou reembolsar.</Alert>}
            <div data-previous-issue={previousIssue ? 'true' : undefined}>
              {!r.preparation?.issue && (!err && !['error', 'failed', 'blocked'].includes(r.preparation?.status ?? '') && <PreparationLoading stage={r.preparation?.stage} />)}
            </div>
            <p className="small muted">Seus {r.minutes} min ainda não começaram. Se o console não ficar pronto a tempo, a reserva vai para resolução.</p>
          </> : <>
            <p className="muted">Tempo restante do período contratado</p>
            <div className="countdown">{duration((new Date(r.contract_ends_at ?? r.ends_at).getTime() - now()) / 1000)}</div>
          </>) : r.status === 'pending_payment' ? <Link className="btn primary" href={`/checkout/${r.id}`}>Concluir pagamento{r.total_cents !== undefined && ` (${money(r.total_cents)})`}</Link>
            : <p className="muted">Esta reserva está {RESERVATION_STATUS[r.status].toLowerCase()}.</p>}
          {['confirmed', 'active'].includes(r.status) && !prepExpired && (
            <button className="btn primary block" style={{ marginTop: 14, minHeight: 48, height: 'auto', paddingBlock: 10 }} disabled={!canJoin || joining || savingBroadcast} onClick={join}>
              {prepBlocked ? pauseButton : preparingConsole ? 'Preparando o console…' : canJoin ? 'Começar a jogar' : 'O botão será liberado no horário de início'}</button>)}
          {err && <div style={{ marginTop: 10 }}><Alert inline kind="error">{err}</Alert></div>}
          {r.public_queue && r.public_queue.length > 0 && (
            <div className="waiting-queue">
              <div className="spread"><h2 style={{ margin: 0, fontSize: 18 }}>Fila de {r.game.title}</h2>
                <span className="small muted">{r.public_queue.length} {r.public_queue.length === 1 ? 'pessoa' : 'pessoas'}</span></div>
              <p className="small muted">A posição e o início estimado consideram todas as reservas do console, inclusive de outros jogos.</p>
              <QueueList items={r.public_queue} maxVisible={5} />
            </div>)}
        </section>
        <section className="card stack waiting-card-prep">
          <Collapsible title="Prepare-se">
          <div className="row" role="radiogroup" aria-label="Dispositivo de entrada">
            <button className={`btn ${device === 'gamepad' ? 'primary' : ''}`} role="radio" aria-checked={device === 'gamepad'} onClick={() => setDevice('gamepad')}><Gamepad2 size={16} />Controle</button>
            {kbAllowed && <button className={`btn ${device === 'keyboard_mouse' ? 'primary' : ''}`} role="radio" aria-checked={device === 'keyboard_mouse'} onClick={() => setDevice('keyboard_mouse')}><Keyboard size={16} />Teclado e mouse</button>}
          </div>
          <InputTester mode={device} />
          </Collapsible>
        </section>
        <section className="card stack waiting-card-tests">
          <Collapsible title="Teste áudio e conexão">
          <div className="prep-tests">
            <div className="prep-audio">
              <button className="btn sm" onClick={testAudio}><Volume2 size={15} aria-hidden />Testar áudio</button>
              <span className="small dim">{audioOk ? 'Ouviu um bipe? Então o áudio está funcionando.' : 'Toca um bipe curto nos seus fones/alto-falantes.'}</span>
            </div>
            <NetworkTest autoRun reservationId={r.id} source="waiting_room" />
          </div>
          </Collapsible>
        </section>
        </div>
        <div className="waiting-col">
        <SpectatorVideo key={r.id} ref={spectator} reservationId={r.id} state={r.spectator} onSaved={reload}
          onSavingChange={setSavingBroadcast}
          publicStream={publicStream} title={r.game.title} sharePath={`/jogos/${r.game.slug}`} canJoin={r.can_join} />
        <section className="card small waiting-card-policy waiting-card-reservation">
          <div className="waiting-section">
            <h3 className={detailStyles.title}><Ticket aria-hidden size={18} />Sua reserva</h3>
            <div className={detailStyles.rows}>
              <dl>
                <div><dt><Hash aria-hidden size={16} />Código</dt><dd>{r.code}</dd></div>
                <div><dt><Gamepad2 aria-hidden size={16} />Jogo</dt><dd>{r.game.title}</dd></div>
                <div><dt><MonitorPlay aria-hidden size={16} />Console</dt><dd>{r.console_name}</dd></div>
                <div><dt><CalendarClock aria-hidden size={16} />Data e horário</dt><dd>{shortRange(r.starts_at, r.ends_at)}</dd></div>
                <div><dt><Clock3 aria-hidden size={16} />Duração</dt><dd>{minutesLabel(r.minutes)}</dd></div>
                {r.total_cents !== undefined && <div><dt><Wallet aria-hidden size={16} />Valor total</dt><dd>{moneyWithCents(r.total_cents)}</dd></div>}
                {r.discount_cents > 0 && <div><dt><BadgePercent aria-hidden size={16} />Desconto</dt><dd>-{moneyWithCents(r.discount_cents)}</dd></div>}
              </dl>
            </div>
          </div>
          {!prepExpired && cancelSection}
          {confirmation}
        </section>
        <section className="card small waiting-card-policy">
          <div className="waiting-section">
            <h3>Política de alocação</h3>
            {policyLines.length > 0 && (
              <ul className="waiting-policy-list">
                {policyLines.map((item, idx) => <li key={idx}>{item}</li>)}
              </ul>
            )}
          </div>
          <div className="waiting-section">
            <h3>Precisa de ajuda?</h3>
            <div className="waiting-help-links">
              <Link className="btn sm" href="/suporte">Suporte</Link>
              <Link className="btn sm" href="/politica-cancelamento">Cancelamento e reembolso</Link>
            </div>
          </div>
        </section>
        </div>
      </div>
    </div>
    </>
  );
}
export default function Page() { return <RequireAuth><Room /></RequireAuth>; }
