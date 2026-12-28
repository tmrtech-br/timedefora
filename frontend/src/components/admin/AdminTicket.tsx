'use client';
import { useAction } from '@/components/admin/common';
import TicketStatus from '@/components/admin/TicketStatus';
import { dateTime, moneyWithCents, PAYMENT_STATUS, RESERVATION_STATUS, SESSION_STATUS } from '@/lib/format';
import styles from '@/app/suporte/support.module.css';
import TicketConversation, { type Ticket } from '@/app/suporte/TicketConversation';

const ACCOUNT_STATUS: Record<string, string> = { active: 'Ativa', suspended: 'Suspensa', pending_verification: 'E-mail não confirmado' };

export default function AdminTicket({ id, hidden = false, inDialog = false }: { id: string; hidden?: boolean; inDialog?: boolean }) {
  const { run, msg } = useAction();
  const panel = ({ subject, status, client, reservations, sessions, payments }: Ticket, reload: () => unknown) => <>
    {msg}
    {client && <section className="card small" aria-label="Dados do cliente">
      <b>Cliente</b><dl className={styles.client}>
        <dt>Nome</dt><dd>{client.full_name}</dd><dt>Usuário</dt><dd>{client.username}</dd>
        <dt>E-mail</dt><dd>{client.email}</dd><dt>Conta</dt><dd>{ACCOUNT_STATUS[client.status] ?? client.status} · desde {dateTime(client.created_at)}</dd>
      </dl>
    </section>}
    {reservations && <section className="card small" aria-label="Reservas recentes"><b>Reservas recentes</b>
      {reservations?.length ? <ul>{reservations.map((r) => <li key={r.code}>{r.code} · {RESERVATION_STATUS[r.status] ?? r.status} · {dateTime(r.starts_at)} – {dateTime(r.ends_at)}</li>)}</ul> : <p>Nenhuma reserva recente.</p>}
    </section>}
    {sessions && <section className="card small" aria-label="Sessões recentes"><b>Sessões recentes</b>
      {sessions?.length ? <ul>{sessions.map((s, i) => <li key={i}>{SESSION_STATUS[s.status] ?? s.status} · {dateTime(s.contract_starts_at)} – {dateTime(s.contract_ends_at)}</li>)}</ul> : <p>Nenhuma sessão recente.</p>}
    </section>}
    {payments && <section className="card small" aria-label="Pagamentos recentes"><b>Pagamentos recentes</b>
      {payments.length ? <ul>{payments.map((p, i) => <li key={i}>{PAYMENT_STATUS[p.status] ?? p.status} · {moneyWithCents(p.amount_cents)} · {dateTime(p.created_at)}</li>)}</ul> : <p>Nenhum pagamento recente.</p>}
    </section>}
    <div className="row"><span>Status</span><TicketStatus id={id} subject={subject} status={status} run={run} onSaved={reload} /></div>
  </>;
  return <TicketConversation key={id} id={id} audit hidden={hidden} inDialog={inDialog} panel={panel} />;
}
