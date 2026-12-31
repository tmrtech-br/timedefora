'use client';
import { useEffect, useState } from 'react';
import DateFilter from '@/components/DateFilter';
import styles from '../pagamentos/payments.module.css';
import table from '@/components/ResponsiveTable.module.css';
import detailsStyles from './sessoes.module.css';
import StatusPanel from '@/components/StatusPanel';
import { DropdownActions, useConfirm } from '@/components/admin/common';
import ReservationDetails from '@/components/ReservationDetails';
import RefundList from '@/components/RefundList';
import RecoveryPanel from '@/components/RecoveryPanel';
import Link from 'next/link';
import RequireAuth from '@/components/RequireAuth';
import { Alert, Empty, ErrorBox, ModalShell, PageHeader, Skeleton, StatusPill } from '@/components/ui';
import { useApi } from '@/lib/hooks';
import { ApiError, post } from '@/lib/api';
import { toast } from '@/components/Toaster';
import { CANCEL_REQUEST_STATUS, RESERVATION_STATUS, dateTime, moneyWithCents, time } from '@/lib/format';
import type { Reservation } from '@/lib/types';
import { BusyOverlay } from '@/components/busy/Busy';

const UPCOMING = ['pending_payment', 'confirmed', 'active', 'needs_resolution'];   // mesmo recorte do scope=upcoming da API
const initialFilters = { search: '', status: '', mode: '', from: '', to: '' };
const localDate = new Intl.DateTimeFormat('sv-SE', { timeZone: 'America/Fortaleza' });

/** Por que a reserva não está mais disponível (aberta a partir de um e-mail/notificação antigo). */
function endedReason(r: Reservation): string {
  switch (r.status) {
    case 'completed': return 'já foi concluída: o tempo contratado terminou.';
    case 'no_show': return 'foi encerrada por ausência: o console ficou pronto, mas a sessão não foi iniciada dentro do período.';
    case 'cancelled': return `foi cancelada${r.cancel_reason ? ` (${r.cancel_reason})` : ''}.`;
    case 'expired': return 'expirou porque o pagamento não foi concluído dentro do prazo.';
    case 'refunded': return 'foi reembolsada.';
    case 'needs_resolution': return `está em resolução pela equipe. ${r.resolution_notes || ''}`.trim();
    default: return `está ${(RESERVATION_STATUS[r.status] || r.status).toLowerCase()}.`;
  }
}

type ReservationRoom = Reservation & {
  preparation?: { status: string; message: string } | null;
  recovery?: { minutes: number; refund_cents: number } | null;
};

function DetailsModal({ id, onClose }: { id: string; onClose: () => void }) {
  const { data: r, error, reload } = useApi<ReservationRoom>(`/reservations/${id}/waiting-room`, 2500);
  return <ModalShell title="Detalhes da reserva" allowEscape compact onClose={onClose}>
    {error && <><ErrorBox error={error} onRetry={reload} /><div className="row"><Link className="btn" href="/suporte">Abrir suporte</Link></div></>}
    {!r && !error && <Skeleton h={200} />}
    {r && <div className={`stack ${detailsStyles.content}`}>
      <p>{r.game.title} · {r.console_name} · reserva {r.code}</p>
      <div><StatusPill status={r.status} map={RESERVATION_STATUS} /></div>
      {r.preparation?.message && <Alert inline kind="warn">{r.preparation.message}</Alert>}
      {(r.resolution_notes || r.cancel_reason) && <StatusPanel kind="warn" title={r.status === 'needs_resolution' ? 'Em análise pela equipe' : 'Motivo do encerramento'}><p>{r.resolution_notes || r.cancel_reason}</p></StatusPanel>}
      {r.recovery && <RecoveryPanel reservationId={r.id} gameTitle={r.game.title} totalMinutes={r.minutes} paidCents={r.total_cents} />}
      <ReservationDetails reservation={r} />
      {r.cancellation_request && <StatusPanel kind="info" title={`Solicitação de cancelamento: ${CANCEL_REQUEST_STATUS[r.cancellation_request.status] || r.cancellation_request.status}`}>
        {r.cancellation_request.decision_notes && <p>{r.cancellation_request.decision_notes}</p>}
      </StatusPanel>}
      <div className="row"><Link className="btn" href="/suporte">Abrir suporte</Link>
        <Link className="btn primary" href={`/jogos/${r.game.slug}`}>{r.status === 'completed' ? 'Jogar de novo' : 'Reservar de novo'}</Link></div>
    </div>}
  </ModalShell>;
}

function Sessoes() {
  const res = useApi<Reservation[]>('/me/reservations', 10000);
  const [leaving, setLeaving] = useState('');
  const [draft, setDraft] = useState(initialFilters);
  const [filters, setFilters] = useState(initialFilters);
  const [details, setDetails] = useState<string | null>(null);
  const [endedId, setEndedId] = useState<string | null>(null);
  const [moreFilters, setMoreFilters] = useState(false);
  const [sure, confirmation] = useConfirm();
  useEffect(() => { try { setEndedId(new URLSearchParams(window.location.search).get('encerrada')); } catch { /* sem URL */ } }, []);
  const ended = endedId ? res.data?.find((r) => r.id === endedId) : undefined;
  const rows = res.data?.filter((r) => {
    const date = localDate.format(new Date(r.starts_at));
    return (!filters.search || [r.code, r.game.title, r.console_name].some((value) => value?.toLowerCase().includes(filters.search)))
      && (!filters.status || r.status === filters.status) && (!filters.mode || r.mode === filters.mode)
      && (!filters.from || date >= filters.from) && (!filters.to || date <= filters.to);
  });
  const extraCount = [filters.status, filters.mode, filters.from, filters.to].filter(Boolean).length;
  async function giveUp(r: Reservation) {
    const confirmed = await sure({
      title: 'Desistir desta reserva?', confirm: 'Desistir da reserva', danger: true, compact: true,
      message: <>A reserva <b>{r.code}</b> ({r.game.title}) será cancelada e o horário liberado. Se você já fez o Pix, volte e aguarde a confirmação.</>,
    });
    if (!confirmed || leaving) return;
    setLeaving(r.id);
    try { await post(`/reservations/${r.id}/cancel`, { reason: 'Desistiu antes de pagar' }); toast('ok', 'Reserva provisória cancelada. O horário foi liberado.'); }
    catch (e) { toast('error', e instanceof ApiError ? e.message : 'Não foi possível cancelar.'); }
    setLeaving('');
    res.reload();
  }
  const renderTable = (list: Reservation[]) => (
        <div className={`table-wrap card max10 ${table.cards}`}><table className="table" role="table"><thead><tr><th>Jogo</th><th>Período</th><th>Valor</th><th>Status</th><th><span className="sr-only">Ações</span></th></tr></thead>
          <tbody>{list.map((r) => (
            <tr key={r.id} role="row" data-reservation-id={r.id}><td role="cell" data-label="Jogo"><b>{r.game.title}</b><div className="small dim">{r.console_name} · {r.code}</div></td>
              <td role="cell" data-label="Período">{dateTime(r.starts_at)} – {time(r.ends_at)}<div className="small dim">{r.mode === 'queue' ? 'início estimado' : 'horário fixo'}</div></td>
              <td role="cell" data-label="Valor">{moneyWithCents(r.total_cents)}</td><td role="cell" data-label="Status"><StatusPill status={r.status} map={RESERVATION_STATUS} /></td>
              <td role="cell" className={table.actions}>{r.status === 'pending_payment' ? <div className={detailsStyles.actions}>
                <Link className="btn primary" href={`/checkout/${r.id}`}>Pagar</Link>
                <DropdownActions label={`Ações da reserva ${r.code}`} actions={[{ id: 'cancel', label: leaving ? (leaving === r.id ? 'Cancelando…' : 'Desistir (aguarde o cancelamento)') : 'Desistir',
                  disabled: Boolean(leaving), execute: () => giveUp(r) }]} />
              </div> : ['confirmed', 'active'].includes(r.status) ? <Link className="btn primary" href={`/sessoes/${r.id}`}>Sala de espera</Link>
                : <DropdownActions label={`Ações da reserva ${r.code}`} actions={[{ id: 'details', label: 'Detalhes', execute: () => setDetails(r.id) }]} />}</td></tr>

          ))}</tbody></table></div>
  );
  const upcoming = rows?.filter((r) => UPCOMING.includes(r.status)).sort((x, y) => x.starts_at.localeCompare(y.starts_at)) ?? [];
  const past = rows?.filter((r) => !UPCOMING.includes(r.status)) ?? [];
  return (
    <>
      <PageHeader title="Minhas sessões" subtitle="Acompanhe suas reservas e sessões em andamento.">
        <Link className="btn" href="/sessoes/historico">Histórico de sessões</Link>
      </PageHeader>
      <ErrorBox error={res.error} onRetry={res.reload} />
      {ended && <div style={{ marginBottom: 16 }}>
        <StatusPanel kind={ended.status === 'needs_resolution' ? 'warn' : 'info'} title={ended.status === 'needs_resolution' ? 'Reserva em análise' : 'Reserva encerrada'}>
          <p>A reserva <b>{ended.code}</b> ({ended.game.title}) {endedReason(ended)}</p>
        </StatusPanel>
        <RefundList reservationId={ended.id} />
      </div>}
      <form className={styles.filters} onSubmit={(e) => { e.preventDefault(); setFilters({ ...draft, search: draft.search.trim().toLowerCase() }); }}>
        <label className="field">Buscar
          <input type="search" maxLength={50} placeholder="Código, jogo ou console" value={draft.search} onChange={(e) => setDraft({ ...draft, search: e.target.value })} />
        </label>
        <div id="session-more-filters" className={styles.extra} data-open={moreFilters}>
        <label className="field">Status
          <select value={draft.status} onChange={(e) => setDraft({ ...draft, status: e.target.value })}>
          <option value="">Todos</option>{Object.entries(RESERVATION_STATUS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        <label className="field">Tipo de reserva
          <select value={draft.mode} onChange={(e) => setDraft({ ...draft, mode: e.target.value })}>
          <option value="">Todos</option><option value="queue">Fila</option><option value="scheduled">Horário fixo</option>
          </select>
        </label>
        <DateFilter label="Data inicial" max={draft.to} value={draft.from} onChange={(from) => setDraft({ ...draft, from })} />
        <DateFilter label="Data final" min={draft.from} value={draft.to} onChange={(to) => setDraft({ ...draft, to })} />
        </div>
        <div className="row">
          <button className="btn primary">Filtrar</button>
          <button type="button" className={`btn ${styles.toggle}`} aria-expanded={moreFilters} aria-controls="session-more-filters" onClick={() => setMoreFilters(!moreFilters)}>
            {moreFilters ? 'Menos filtros' : extraCount ? `Mais filtros (${extraCount})` : 'Mais filtros'}</button>
          <button type="button" className="btn" onClick={() => { setDraft(initialFilters); setFilters(initialFilters); }}>Limpar filtros</button>
        </div>
      </form>
      <BusyOverlay active={!rows && !res.error} level={2} backOnCancel title="Minhas sessões" message="Buscando suas reservas…" />
      <BusyOverlay active={Boolean(leaving)} level={2} title="Desistindo da reserva" message="Cancelando a reserva provisória…" />
      {!rows ? <Skeleton h={160} /> : !rows.length ? <Empty>Nenhuma reserva encontrada. <Link className="link-purple" href="/jogos">Ver catálogo</Link></Empty> : <>
        {upcoming.length > 0 && <section aria-labelledby="sessions-next"><h2 id="sessions-next">Próximas</h2>{renderTable(upcoming)}</section>}
        {past.length > 0 && <section aria-labelledby="sessions-past"><h2 id="sessions-past">Anteriores</h2>{renderTable(past)}</section>}
      </>}
      {details && <DetailsModal key={details} id={details} onClose={() => setDetails(null)} />}
      {confirmation}
    </>
  );
}
export default function Page() { return <RequireAuth><Sessoes /></RequireAuth>; }
