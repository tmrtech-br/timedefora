'use client';
import Link from 'next/link';
import { useParams, useRouter } from 'next/navigation';
import { useEffect, useState } from 'react';
import { Gamepad2, Keyboard, Volume2 } from 'lucide-react';
import InputTester from '@/components/InputTester';
import RecoveryPanel from '@/components/RecoveryPanel';
import NetworkTest from '@/components/NetworkTest';
import { useFeatures } from '@/lib/features';
import QueueList from '@/components/QueueList';
import RequireAuth from '@/components/RequireAuth';
import { Alert, ErrorBox, Field, PageHeader, Skeleton, StatusPill } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { useApi, useServerClock } from '@/lib/hooks';
import { CANCEL_REQUEST_STATUS, RESERVATION_STATUS, dateTime, duration, money, time } from '@/lib/format';
import type { Reservation } from '@/lib/types';

type Room = Reservation & { seconds_to_start: number; can_join: boolean; allocation_policy: string;
  console_ready?: boolean; preparation?: { status: string; message: string; deadline_at?: string | null };
  recovery?: { minutes: number; refund_cents: number } | null };

function Room() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const { data: r, error, reload } = useApi<Room>(`/reservations/${id}/waiting-room`, 2500);
  const now = useServerClock(r?.server_time);
  const [device, setDevice] = useState<'keyboard_mouse' | 'gamepad'>('gamepad');
  const features = useFeatures();
  const kbAllowed = features?.keyboard_mouse_enabled !== false;
  const [audioOk, setAudioOk] = useState(false);
  const [err, setErr] = useState('');
  const [reason, setReason] = useState('');
  const [msg, setMsg] = useState('');
  const [joining, setJoining] = useState(false);
  useEffect(() => { if (!kbAllowed && device === 'keyboard_mouse') setDevice('gamepad'); }, [kbAllowed, device]);
  const ended = r && !r.recovery && ['completed', 'no_show', 'cancelled', 'expired', 'needs_resolution', 'refunded'].includes(r.status);
  const [liveReservationId, setLiveReservationId] = useState<string | null>(null);
  const endedWhileOpen = ended && r.id === liveReservationId;
  useEffect(() => { if (r && !ended) setLiveReservationId(r.id); }, [r, ended]);
  useEffect(() => { if (endedWhileOpen && r) router.replace(`/sessoes?encerrada=${r.id}`); }, [endedWhileOpen, r, router]);
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!r) return <Skeleton h={300} />;
  if (ended && !endedWhileOpen) return <div className="stack">
    <PageHeader title="Detalhes da reserva" subtitle={`${r.game.title} · ${r.console_name} · reserva ${r.code}`}><StatusPill status={r.status} map={RESERVATION_STATUS} /></PageHeader>
    {(r.resolution_notes || r.cancel_reason) && <Alert kind="warn">{r.resolution_notes || r.cancel_reason}</Alert>}
    <section className="card session-summary">
      <dl className="console-summary-grid">
        <div><dt>Jogo</dt><dd>{r.game.title}</dd></div>
        <div><dt>Console</dt><dd>{r.console_name}</dd></div>
        <div><dt>Reserva</dt><dd><code>{r.code}</code></dd></div>
        <div><dt>Situação</dt><dd>{RESERVATION_STATUS[r.status] ?? r.status}</dd></div>
        <div><dt>{r.mode === 'queue' ? 'Modo' : 'Horário marcado'}</dt><dd>{r.mode === 'queue' ? 'Fila' : 'Horário fixo'}</dd></div>
        <div><dt>Início</dt><dd>{dateTime(r.starts_at)}</dd></div>
        <div><dt>Fim</dt><dd>{dateTime(r.ends_at)}</dd></div>
        <div><dt>Tempo contratado</dt><dd>{r.minutes} min</dd></div>
        <div><dt>Valor</dt><dd>{money(r.total_cents)}</dd></div>
      </dl>
    </section>
    {r.cancellation_request && <Alert kind="info"><span>Solicitação de cancelamento: <b>{CANCEL_REQUEST_STATUS[r.cancellation_request.status] || r.cancellation_request.status}</b> {r.cancellation_request.decision_notes}</span></Alert>}
    <div className="row"><Link className="btn" href="/sessoes">Voltar para sessões</Link><Link className="btn" href="/sessoes/historico">Histórico de sessões</Link>
      <Link className="btn primary" href={`/jogos/${r.game.slug}`}>Jogar de novo</Link></div>
  </div>;
  const startIn = (new Date(r.starts_at).getTime() - now()) / 1000;
  // O botão só libera com o console PRONTO (acordado e jogo aberto), informado pelo servidor; até lá a tela
  // mostra o andamento da preparação e o tempo do cliente ainda não começou.
  const preparingConsole = r.status === 'confirmed' && startIn <= 0 && !r.console_ready;
  const prepRemaining = r.preparation?.deadline_at ? (new Date(r.preparation.deadline_at).getTime() - now()) / 1000 : null;
  const prepExpired = preparingConsole && prepRemaining !== null && prepRemaining <= 0;
  const prepMessage = r.preparation?.message ?? '';
  const prepLabel = /PSN não encontrou o PS4/i.test(prepMessage)
    ? 'A PSN ainda não encontrou o console'
    : /conectando ao console|aguardando a imagem|conexão.*console/i.test(prepMessage)
    ? 'Conectando ao console pelo Remote Play'
    : /já aberto|jogo aberto; aguardando/i.test(prepMessage) ? 'Conferindo a imagem do jogo'
      : r.preparation?.status === 'waiting' ? 'Aguardando a preparação do console' : 'Preparando o jogo no console';
  const canJoin = ['confirmed', 'active'].includes(r.status) && startIn <= 0 && !!r.console_ready
    && new Date(r.ends_at).getTime() > now();
  async function join() {
    if (joining) return;
    setErr(''); setJoining(true);
    try {
      const j = await post<{ session_id: string; input_token: string; connection_id: string }>(`/reservations/${id}/join`, { input_device: device });
      try { sessionStorage.setItem(`lp_input_${j.session_id}`, j.input_token); sessionStorage.setItem(`lp_conn_${j.session_id}`, j.connection_id); } catch { /* armazenamento indisponível */ }
      router.push(`/jogar/${j.session_id}`);
    } catch (e) { setErr(e instanceof ApiError ? e.message : 'Erro ao entrar.'); reload(); }
    finally { setJoining(false); }
  }
  async function cancel() {
    try { const res = await post<{ message: string }>(`/reservations/${id}/cancel`, { reason }); setMsg(res.message); reload(); }
    catch (e) { setErr(e instanceof ApiError ? e.message : 'Erro.'); }
  }
  async function testAudio() {
    const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    const ctx = new Ctx(); const o = ctx.createOscillator(); o.frequency.value = 440; o.connect(ctx.destination); o.start(); setTimeout(() => { o.stop(); ctx.close(); setAudioOk(true); }, 400);
  }
  return (
    <div className="stack">
      <PageHeader title="Sala de espera" subtitle={`${r.game.title} · ${r.console_name} · reserva ${r.code}`}><StatusPill status={r.status} map={RESERVATION_STATUS} /></PageHeader>
      {r.resolution_notes && <Alert kind="warn">{r.resolution_notes}</Alert>}
      {r.recovery && <RecoveryPanel reservationId={r.id} gameTitle={r.game.title} />}
      <div className="grid2">
        <section className="card" style={{ textAlign: 'center' }}>
          {['confirmed', 'active'].includes(r.status) ? (startIn > 0 ? <>
            <p className="muted">{r.mode === 'queue' ? 'Início estimado em' : 'Começa em'}</p>
            <div className="countdown" aria-live="polite">{duration(startIn)}</div>
            <p>{dateTime(r.starts_at)} – {time(r.ends_at)} · {r.minutes} min</p>
            {startIn <= 300 && <Alert kind="info">Sua vez está chegando! Prepare controle ou teclado/mouse e verifique sua conexão.</Alert>}
          </> : prepExpired ? <>
            <Alert kind="warn">O prazo para preparar o console terminou. Seus minutos de jogo não começaram. Você já pode sair da sala.</Alert>
            <div className="row" style={{ justifyContent: 'center', marginTop: 14 }}>
              <Link className="btn" href="/sessoes">Voltar para sessões</Link>
              <Link className="btn" href="/suporte">Abrir suporte</Link>
            </div>
          </> : preparingConsole ? <>
            <p className="muted" role="status">{prepLabel}</p>
            {prepRemaining !== null && <>
              <div className="small muted">Tempo máximo restante</div>
              <div className="countdown" aria-live="off">{duration(Math.ceil(prepRemaining))}</div>
            </>}
            <p className="small muted">Seus {r.minutes} min ainda não começaram. Se o console não ficar pronto a tempo, a reserva vai para resolução.</p>
          </> : <>
            <p className="muted">Tempo restante do período contratado</p>
            <div className="countdown">{duration((new Date(r.ends_at).getTime() - now()) / 1000)}</div>
          </>) : r.status === 'pending_payment' ? <Link className="btn primary" href={`/checkout/${r.id}`}>Concluir pagamento ({money(r.total_cents)})</Link>
            : <p className="muted">Esta reserva está {RESERVATION_STATUS[r.status].toLowerCase()}.</p>}
          {['confirmed', 'active'].includes(r.status) && !prepExpired && (
            <button className="btn primary block" style={{ marginTop: 14, height: 48 }} disabled={!canJoin || joining} onClick={join}>
              {preparingConsole ? 'Preparando o console…' : canJoin ? 'Começar a jogar' : 'O botão será liberado no horário de início'}</button>)}
          {err && <div style={{ marginTop: 10 }}><Alert kind="error">{err}</Alert></div>}
          {r.public_queue && r.public_queue.length > 0 && (
            <div className="waiting-queue">
              <div className="spread"><h2 style={{ margin: 0, fontSize: 18 }}>Fila do console</h2>
                <span className="small muted">{r.public_queue.length} {r.public_queue.length === 1 ? 'pessoa' : 'pessoas'}</span></div>
              <QueueList items={r.public_queue} maxVisible={5} />
            </div>)}
        </section>
        <section className="card stack">
          <h2>Prepare-se</h2>
          <div className="row" role="radiogroup" aria-label="Dispositivo de entrada">
            <button className={`btn ${device === 'gamepad' ? 'primary' : ''}`} role="radio" aria-checked={device === 'gamepad'} onClick={() => setDevice('gamepad')}><Gamepad2 size={16} />Controle</button>
            {kbAllowed && <button className={`btn ${device === 'keyboard_mouse' ? 'primary' : ''}`} role="radio" aria-checked={device === 'keyboard_mouse'} onClick={() => setDevice('keyboard_mouse')}><Keyboard size={16} />Teclado e mouse</button>}
          </div>
          <InputTester mode={device} />
          <div className="prep-tests">
            <div><button className="btn sm" onClick={testAudio}><Volume2 size={15} aria-hidden />Testar áudio</button>
              <span className="small dim">{audioOk ? 'Ouviu um bipe? Então o áudio está funcionando.' : 'Toca um bipe curto nos seus fones/alto-falantes.'}</span></div>
            <NetworkTest />
          </div>
        </section>
      </div>
      <section className="card small"><h3>Política de alocação</h3><p className="muted">{r.allocation_policy}</p>
        {r.status === 'confirmed' && !prepExpired && !r.cancellation_request && (
          <div className="stack" style={{ maxWidth: 520 }}>
            <Field label="Solicitar cancelamento (motivo)"><input maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
            <button className="btn danger" disabled={reason.length < 3} onClick={cancel}>Solicitar cancelamento</button>
          </div>)}
        {r.cancellation_request && <p>Solicitação de cancelamento: <b>{CANCEL_REQUEST_STATUS[r.cancellation_request.status] || r.cancellation_request.status}</b> {r.cancellation_request.decision_notes}</p>}
        {msg && <Alert kind="ok">{msg}</Alert>}
      </section>
    </div>
  );
}
export default function Page() { return <RequireAuth><Room /></RequireAuth>; }
