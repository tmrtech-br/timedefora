'use client';
import { useEffect, useState } from 'react';
import { useRouter } from 'next/navigation';
import { CalendarClock, Gamepad2, Undo2 } from 'lucide-react';
import { Alert } from '@/components/ui';
import { BusyButton } from '@/components/busy/Busy';
import { ApiError, get, post } from '@/lib/api';
import { dateTime, money } from '@/lib/format';

type Suggestion = { game_id: string; title: string; starts_at: string; console: string; console_id: string };
type Options = {
  minutes: number; refund_cents: number;
  same_game: Suggestion | null;
  other_games: Suggestion[];
  suggestions: Suggestion[];
};

/** Falha da plataforma: o cliente escolhe remarcar (sem custo) ou receber o estorno. */
export default function RecoveryPanel({ reservationId, gameTitle }: { reservationId: string; gameTitle: string }) {
  const router = useRouter();
  const [opts, setOpts] = useState<Options | null>(null);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState('');
  const [sending, setSending] = useState('');   // qual botão gira: 'refund' ou a sugestão de horário
  useEffect(() => {
    let active = true;
    get<Options>(`/reservations/${reservationId}/recovery`).then((value) => { if (active) setOpts(value); })
      .catch((e) => { if (active) setErr(e instanceof ApiError ? e.message : 'Não foi possível carregar as opções.'); });
    return () => { active = false; };
  }, [reservationId]);

  async function reschedule(option: Suggestion) {
    setBusy(true); setSending(`${option.game_id}:${option.console_id}`); setErr('');
    try {
      const r = await post<{ reservation_id: string; code: string }>(`/reservations/${reservationId}/reschedule`, {
        game_id: option.game_id, console_id: option.console_id, expected_starts_at: option.starts_at });
      router.push(`/sessoes/${r.reservation_id}`);
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : 'Não foi possível remarcar.');
      if (e instanceof ApiError && e.code === 'recovery_slot_changed') {
        setOpts(null);
        try { setOpts(await get<Options>(`/reservations/${reservationId}/recovery`)); }
        catch { setErr('Não foi possível atualizar as sugestões. Recarregue a página para escolher novamente.'); }
      }
      setBusy(false); setSending('');
    }
  }
  async function refund() {
    setBusy(true); setSending('refund'); setErr('');
    try {
      const r = await post<{ status: string; amount_cents: number }>(`/reservations/${reservationId}/platform-refund`);
      if (r.status === 'failed') { setErr('O estorno foi recusado. Você pode tentar novamente ou escolher remarcar.'); return; }
      setDone(r.status === 'completed' ? `Estorno de ${money(r.amount_cents)} enviado para o seu Pix. Pode levar alguns minutos para aparecer.`
        : 'Estorno solicitado. Nossa equipe vai concluir e você será avisado.');
    } catch (e) { setErr(e instanceof ApiError ? e.message : 'Não foi possível solicitar o estorno.'); }
    finally { setBusy(false); setSending(''); }
  }

  if (done) return <Alert kind="ok">{done}</Alert>;
  return (
    <section className="stack recovery-panel" aria-label="Remarcar ou receber estorno">
      <p className="small muted" style={{ margin: 0 }}>Falha da plataforma: você não paga nada a mais.
        {opts && (opts.minutes > 0 ? ` Você tem ${opts.minutes} min de crédito em ${gameTitle}.`
          : ' Um estorno já comprometeu parte do crédito. Você pode solicitar o saldo restante em dinheiro.')}</p>
      {err && <Alert kind="error">{err}</Alert>}
      {!opts && !err && <p className="small muted" role="status">Procurando o horário livre mais próximo…</p>}
      {opts && <>
        {!opts.same_game && opts.minutes > 0 && <Alert kind="info">Não há horário livre agora para {gameTitle} com {opts.minutes} min.
          Você pode solicitar o estorno abaixo.</Alert>}
        <div className="recovery-actions">
          {opts.suggestions.map((g, i) => (
            <BusyButton key={`${g.game_id}:${g.console_id}`} className={`btn${i === 0 ? ' primary' : ''}`} busy={sending === `${g.game_id}:${g.console_id}`} busyLabel="Remarcando…" disabled={busy} onClick={() => reschedule(g)}>
              {i === 0 ? <CalendarClock size={16} aria-hidden /> : <Gamepad2 size={16} aria-hidden />}
              <span>Remarcar {g.title}: {dateTime(g.starts_at)} ({opts.minutes} min, {g.console})</span>
            </BusyButton>))}
          {opts.refund_cents > 0 && <BusyButton className="btn" busy={sending === 'refund'} busyLabel="Solicitando estorno…" disabled={busy} onClick={refund}>
            <Undo2 size={16} aria-hidden /><span>Receber estorno de {money(opts.refund_cents)} via Pix</span></BusyButton>}
        </div>
      </>}
    </section>
  );
}
