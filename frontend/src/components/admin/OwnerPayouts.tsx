'use client';
import { useState } from 'react';
import DateFilter from '@/components/DateFilter';
import { Alert, Field, Modal } from '@/components/ui';
import AdminHeader from './AdminHeader';
import { post } from '@/lib/api';
import { dateTime, money } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { DataTable, DropdownActions, useAction } from './common';
import styles from './OwnerPayouts.module.css';

type Payout = {
  id: string; amount_cents: number; status: string; destination_kind: string | null; destination_masked: string | null;
  destination?: Record<string, string> | null; scheduled_for: string; owner_username: string; owner_email: string;
  game: string; session_ended_at: string; reservation_code: string; last_error: string | null;
};
export const PAYOUT_STATUS: Record<string, string> = {
  scheduled: 'Agendado', waiting_destination: 'Sem Pix/conta cadastrados', awaiting_manual: 'Aguardando pagamento',
  processing: 'Enviando', paid: 'Pago', failed: 'Falhou', cancelled: 'Cancelado (apuração mudou)',
};
const ACCOUNT_TYPE: Record<string, string> = { checking: 'Corrente', savings: 'Poupança' };
const DEFAULT_FILTERS = { search: '', status: 'open', date_from: '', date_to: '', view: 'real' };

function DestinationText({ d, kind }: { d: Record<string, string> | null | undefined; kind: string | null }) {
  if (!d) return <span className="muted">—</span>;
  if (kind === 'pix') return <span>Pix: <b>{d.pix_key}</b></span>;
  return <span>Banco {d.bank_code} · Ag. {d.branch} · Conta {d.account_number} ({ACCOUNT_TYPE[d.account_type] ?? d.account_type}) · Titular {d.holder_document}</span>;
}

/** Repasses aos proprietários: com o provedor "manual", a equipe paga pelo banco e marca como pago aqui. */
export default function OwnerPayouts() {
  const [draft, setDraft] = useState(DEFAULT_FILTERS);
  const [filters, setFilters] = useState(DEFAULT_FILTERS);
  const query = new URLSearchParams(Object.entries(filters).filter(([, value]) => value !== ''));
  const list = useApi<Payout[]>(`/admin/owner-payouts?${query}`, 30000);
  const reviews = useApi<{ id: string; owner_cents: number; hold_reason: string; reservation_code: string; owner_username: string }[]>('/admin/owner-payouts/review', 30000);
  const [paying, setPaying] = useState<Payout | null>(null);
  const [proof, setProof] = useState('');
  const [notes, setNotes] = useState('');
  const { run, msg, busy } = useAction();
  const total = (list.data ?? []).filter((p) => p.status === 'awaiting_manual').reduce((s, p) => s + p.amount_cents, 0);
  return (<div className={`stack ${styles.root}`}>
    <AdminHeader eyebrow="Financeiro" title="Repasses a proprietários" subtitle="Parte do proprietário de cada sessão concluída sem problemas." />
    <section className="card stack">
      {total > 0 && <div><span className="pill amber">A pagar neste filtro: {money(total)}</span></div>}
      <p className="small muted" style={{ margin: 0 }}>Gerados 24 horas após uma sessão concluída sem problemas. Pague pelo banco (Pix ou transferência) e marque como pago:
        o proprietário é avisado e vê o comprovante.</p>
      {msg}
      <form className={styles.filters} onSubmit={(event) => { event.preventDefault(); setFilters({ ...draft, search: draft.search.trim() }); }}>
        <Field label="Buscar"><input type="search" maxLength={120} placeholder="Proprietário, jogo ou reserva" value={draft.search} onChange={(e) => setDraft({ ...draft, search: e.target.value })} /></Field>
        <Field label="Situação"><select value={draft.status} onChange={(e) => setDraft({ ...draft, status: e.target.value })}>
          <option value="open">Em aberto</option><option value="all">Todas</option>
          {Object.entries(PAYOUT_STATUS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></Field>
        <Field label="Origem"><select value={draft.view} onChange={(e) => setDraft({ ...draft, view: e.target.value })}><option value="real">Pagamentos reais</option><option value="test">Teste e simulação</option><option value="check">Origem a conferir</option></select></Field>
        <DateFilter label="Sessão a partir de" value={draft.date_from} max={draft.date_to || undefined} onChange={(date_from) => setDraft({ ...draft, date_from })} />
        <DateFilter label="Sessão até" value={draft.date_to} min={draft.date_from || undefined} onChange={(date_to) => setDraft({ ...draft, date_to })} />
        <div className="row">
          <button className="btn primary" type="submit">Filtrar</button>
          <button className="btn" type="button" onClick={() => { setDraft(DEFAULT_FILTERS); setFilters(DEFAULT_FILTERS); }}>Limpar filtros</button>
        </div>
      </form>
      <DataTable limit={10} rows={list.data} error={list.error?.message} empty="Nenhum repasse encontrado."
        cols={[['Proprietário', (p) => <span>{p.owner_username}<br /><small className="muted">{p.owner_email}</small></span>],
          ['Valor', (p) => <b>{money(p.amount_cents)}</b>], ['Sessão', (p) => `${p.game} · ${p.reservation_code} · ${dateTime(p.session_ended_at)}`],
          ['Destino', (p) => <DestinationText d={p.destination} kind={p.destination_kind} />],
          ['Situação', (p) => PAYOUT_STATUS[p.status] ?? p.status],
          ['', (p) => filters.view === 'real' && (p.status === 'awaiting_manual' || p.status === 'failed')
            ? <DropdownActions label={`Ações do repasse de ${p.owner_username}`} actions={[{ id: 'paid', label: 'Marcar como pago', execute: () => { setPaying(p); setProof(''); setNotes(''); } }]} /> : null]]} />
      {paying && <Modal title={`Repasse de ${money(paying.amount_cents)} para ${paying.owner_username}`} onClose={() => setPaying(null)}>
        <div className="stack">
          <Alert inline kind="info"><DestinationText d={paying.destination} kind={paying.destination_kind} /></Alert>
          <Field label="Link do comprovante (opcional)" hint="https://…"><input maxLength={500} value={proof} onChange={(e) => setProof(e.target.value)} /></Field>
          <Field label="Observação (opcional)"><input maxLength={500} value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
          <div className="row">
            <button className="btn primary" disabled={busy} onClick={() => run(async () => {
              await post(`/admin/owner-payouts/${paying.id}/mark-paid`, { proof_url: proof.trim() || null, notes });
              setPaying(null); list.reload();
            }, 'Repasse marcado como pago. O proprietário foi avisado.')}>Confirmar pagamento</button>
            <button className="btn" onClick={() => setPaying(null)}>Cancelar</button>
          </div>
        </div>
      </Modal>}
    </section>
    <section className="card stack"><h2>Apurações para revisão</h2>
      <DataTable limit={10} rows={reviews.data} error={reviews.error?.message} empty="Nenhuma apuração para revisão."
        cols={[[ 'Reserva', (r) => r.reservation_code ], [ 'Proprietário', (r) => r.owner_username ], [ 'Valor', (r) => money(r.owner_cents) ], [ 'Motivo', (r) => r.hold_reason ]]} />
    </section>
  </div>);
}
