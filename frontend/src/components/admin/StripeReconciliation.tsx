'use client';
import { useState } from 'react';
import { Modal } from '@/components/ui';
import { BusyButton } from '@/components/busy/Busy';
import { api, safeErrorMessage } from '@/lib/api';
import { dateTime, moneyWithCents as money } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { useClientPage } from '@/lib/usePaged';
import { DataTable, Pager } from './common';

type Row = { reservation_code?: string; username?: string | null; status?: string; reason?: string | null; cents?: number; sales?: number; transfer_id?: string };
type Pending = Record<'held' | 'stuck' | 'batch_failures' | 'debts' | 'reversals' | 'divergences' | 'excess' | 'accounts', Row[]>;
type Payout = { amount_cents: number; status: string; arrival_date: number | null; failure: string | null; username?: string };
type Check = {
  checked_at: string; days: number; available_cents: number; pending_cents: number; payouts: Payout[]; account_failures: Payout[];
  differences: { kind: string; transfer_id: string; reservation_code: string | null; system_cents: number | null; stripe_cents: number | null }[];
  waiting: number; partial: boolean; unread_accounts?: string[]; foreign?: number;
};

const GROUPS: [keyof Pending, string][] = [
  ['held', 'Retido, por motivo'], ['stuck', 'Transferências com falha ou sem resposta'], ['batch_failures', 'Falhas de lote'],
  ['debts', 'Dívidas em aberto'], ['reversals', 'Reversões sem resposta'], ['divergences', 'Divergências sem baixa'],
  ['excess', 'Valor a recuperar'], ['accounts', 'Contas de recebedor não ativas'],
];
const STATUS: Record<string, string> = { failed: 'falhou', sending: 'sem resposta', pending: 'pendente', restricted: 'restrita', disabled: 'desativada', paid: 'pago', in_transit: 'a caminho', canceled: 'cancelado' };
const DIFFERENCE: Record<string, string> = {
  sem_registro: 'No Stripe, sem registro no sistema', nao_encontrada: 'Registrada, não encontrada no Stripe',
  valor: 'Valor diferente', revertido: 'Valor revertido diferente', destino: 'Enviada para conta diferente da registrada',
};

const PENDING_COLS: [keyof Row, string, (r: Row) => React.ReactNode][] = [
  ['reservation_code', 'Reserva', (r) => r.reservation_code], ['username', 'Usuário', (r) => r.username],
  ['reason', 'Motivo', (r) => r.reason], ['status', 'Situação', (r) => r.status && (STATUS[r.status] ?? r.status)],
  ['sales', 'Vendas', (r) => r.sales], ['transfer_id', 'Transferência', (r) => r.transfer_id],
  ['cents', 'Valor', (r) => r.cents != null ? money(r.cents) : null],
];
const amount = (cents: number | null) => cents != null ? money(cents) : '—';

/** Grade do cartão: a mesma tabela dos outros cartões (rolagem depois de 10 linhas), em páginas. */
function Grid<T extends Record<string, unknown>>({ rows, cols, empty, resetKey = '' }: {
  rows: T[]; cols: [string, (r: T) => React.ReactNode][]; empty?: string; resetKey?: string;
}) {
  const list = useClientPage(rows, resetKey);
  return <div><DataTable key={list.page} mobileCards="tablet" limit={10} rows={list.rows} empty={empty} cols={cols} /><Pager list={list} /></div>;
}

/** Cada grupo de pendência traz campos diferentes: só entram as colunas que têm valor. */
function PendingGrid({ rows }: { rows: Row[] }) {
  const cols = PENDING_COLS.filter(([key]) => rows.some((r) => r[key] != null && r[key] !== ''));
  return <Grid rows={rows} cols={cols.map(([, title, cell]) => [title, (r: Row) => cell(r) ?? '—'])} />;
}

function PayoutGrid({ rows, resetKey }: { rows: Payout[]; resetKey: string }) {
  return <Grid rows={rows} resetKey={resetKey} cols={[
    ...(rows.some((p) => p.username) ? [['Recebedor', (p: Payout) => p.username ?? '—'] as [string, (p: Payout) => React.ReactNode]] : []),
    ['Valor', (p) => money(p.amount_cents)],
    ['Situação', (p) => [STATUS[p.status] ?? p.status, p.failure].filter(Boolean).join(' · ')],
    ['Chegada', (p) => p.arrival_date ? dateTime(new Date(p.arrival_date * 1000).toISOString()) : '—'],
  ]} />;
}

/** Card 597 (pacote 6): conciliação do Stripe de teste, só leitura, só superadministrador. */
export default function StripeReconciliation() {
  const pending = useApi<Pending>('/admin/stripe-reconciliation');
  const [check, setCheck] = useState<Check | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const data = pending.data;
  const groups = data ? GROUPS.filter(([key]) => data[key]?.length) : [];
  const run = async () => {
    setBusy(true); setError(''); setCheck(null);
    try { setCheck(await api<Check>('/admin/stripe-reconciliation/stripe')); }
    catch (e) { setError(safeErrorMessage(e)); }
    finally { setBusy(false); }
  };
  return <section className="card stack">
    <h2 style={{ margin: 0 }}>Conciliação Stripe (teste)</h2>
    {pending.error && <p className="small" role="alert">Não foi possível carregar as pendências.</p>}
    {!data && !pending.error && <div className="skeleton" role="status" aria-label="Carregando registros" style={{ height: 120 }} />}
    {data && !groups.length && <p className="small muted">Nenhuma pendência registrada no sistema.</p>}
    {groups.map(([key, title]) => <details key={key}>
      <summary className="small" style={{ minHeight: 44, cursor: 'pointer' }}>{title} ({data![key].length})</summary>
      <PendingGrid rows={data![key]} />
    </details>)}
    <div><BusyButton className="btn sm" style={{ minHeight: 44 }} busy={busy} busyLabel="Conferindo…" disabled={busy} onClick={() => void run()}>Conferir no Stripe</BusyButton></div>
    {error && <p className="small" role="alert">{error}</p>}
    {check && <div className="stack small" aria-live="polite">
      <p>Conferido em {dateTime(check.checked_at)}. Saldo disponível {money(check.available_cents)}; a liberar {money(check.pending_cents)}.</p>
      {check.partial && <p role="alert">Conferência parcial: há mais dados do que o limite desta consulta.</p>}
      {check.waiting > 0 && <p>{check.waiting} transferência(s) aguardando confirmação.</p>}
      {!!check.foreign && <p>{check.foreign} transferência(s) de outro ambiente que usa a mesma conta de teste, fora da comparação.</p>}
      {!!check.unread_accounts?.length && <p role="alert">Contas não conferidas (o Stripe recusou): {check.unread_accounts.join(', ')}.</p>}
      <Grid rows={check.differences} resetKey={check.checked_at}
        empty={check.partial ? 'Nenhuma diferença na parte conferida.' : `Nenhuma diferença nas transferências dos últimos ${check.days} dias.`}
        cols={[
          ['Tipo da divergência', (d) => DIFFERENCE[d.kind] ?? d.kind], ['Transferência', (d) => d.transfer_id],
          ['Reserva', (d) => d.reservation_code ?? '—'], ['Valor no Stripe', (d) => amount(d.stripe_cents)],
          ['Valor no sistema', (d) => amount(d.system_cents)],
        ]} />
      <p>Depósitos da plataforma (últimos 20): {check.payouts.length ? '' : 'nenhum.'}</p>
      {!!check.payouts.length && <PayoutGrid rows={check.payouts} resetKey={check.checked_at} />}
      {!!check.account_failures.length && <><p>Depósitos com falha em contas de recebedores:</p>
        <PayoutGrid rows={check.account_failures} resetKey={check.checked_at} /></>}
    </div>}
  </section>;
}

type Report = {
  slot: string; finished_at: string;
  sales: { reservation_code: string; status: string; reason: string | null }[];
  unlinked_held_cents?: number;
  people: { username: string; sent_cents: number; sales: number; offset_cents: number; held_cents: number; reasons: string[] }[];
  totals: { sales_sent: number; sales_held: number; sales_failed: number; sent_cents: number; offset_cents: number; held_cents: number };
};
const SALE: Record<string, string> = { sent: 'enviada', held: 'retida', failed: 'falhou', retry: 'repetindo' };

export function BatchReportButton({ id, slot }: { id: string; slot: string }) {
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const open = async () => {
    setBusy(true); setError('');
    try { setReport(await api<Report>(`/admin/stripe-batches/${id}/report`)); }
    catch (e) { setError(safeErrorMessage(e)); }
    finally { setBusy(false); }
  };
  return <>
    <BusyButton className="btn sm" style={{ minHeight: 44 }} busy={busy} busyLabel="Abrindo…" disabled={busy} onClick={() => void open()}>Ver relatório de {dateTime(slot)}</BusyButton>
    {error && <p className="small" role="alert">{error}</p>}
    {report && <Modal title={`Relatório do lote de ${dateTime(report.slot)}`} onClose={() => setReport(null)}>
      <div className="stack small">
        <p>Fechado em {dateTime(report.finished_at)}: {report.totals.sales_sent} enviada(s), {report.totals.sales_held} retida(s), {report.totals.sales_failed} com falha. Enviado {money(report.totals.sent_cents)}, retido {money(report.totals.held_cents)}, dívidas abatidas {money(report.totals.offset_cents)}.</p>
        <p><strong>Por pessoa</strong></p>
        {!!report.unlinked_held_cents && <p>Retido de streamer sem conta no site: {money(report.unlinked_held_cents)}.</p>}
        <ul>{report.people.map((p, i) => <li key={i}>{p.username}: enviado {money(p.sent_cents)} em {p.sales} venda(s)
          {p.offset_cents ? `, abatido ${money(p.offset_cents)}` : ''}{p.held_cents ? `, retido ${money(p.held_cents)}` : ''}{p.reasons.length ? `. ${p.reasons.join(' ')}` : ''}</li>)}</ul>
        <p><strong>Vendas</strong></p>
        <ul>{report.sales.map((s) => <li key={s.reservation_code}>{s.reservation_code}: {SALE[s.status] ?? s.status}{s.reason ? ` · ${s.reason}` : ''}</li>)}</ul>
      </div>
    </Modal>}
  </>;
}
