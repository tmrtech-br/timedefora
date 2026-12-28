'use client';
import { AtSign, Mail, ShieldCheck, User } from 'lucide-react';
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
    <div className="row"><b>Status do chamado</b><TicketStatus id={id} subject={subject} status={status} run={run} onSaved={reload} /></div>
    {client && <section className="card small" aria-label="Dados do cliente">
      <b>Cliente</b><dl className={styles.client}>
        {([
          [User, 'Nome', client.full_name], [AtSign, 'Usuário', client.username], [Mail, 'E-mail', client.email],
          [ShieldCheck, 'Conta', `${ACCOUNT_STATUS[client.status] ?? client.status} · desde ${dateTime(client.created_at)}`],
        ] as const).map(([Icon, label, value]) => <div key={label}><Icon size={15} aria-hidden /><dt>{label}</dt><dd>{value}</dd></div>)}
      </dl>
    </section>}
    {reservations && <section className={`card small ${styles.history}`} aria-label="Reservas recentes"><b>Reservas recentes</b>
      {reservations.length ? <div className="table-wrap" role="region" aria-label="Tabela de reservas recentes" tabIndex={0}><table className="table">
        <thead><tr><th>Código</th><th>Jogo</th><th>Console</th><th>Data/hora</th><th>Status</th><th>Valor</th></tr></thead>
        <tbody>{reservations.map((r) => <tr key={r.code}>
          <td>{r.code}</td><td>{r.game_title ?? '—'}</td><td>{r.console_name ?? '—'}</td>
          <td>{dateTime(r.starts_at)} – {dateTime(r.ends_at)}</td><td>{RESERVATION_STATUS[r.status] ?? r.status}</td>
          {/* sem Financeiro a API não envia o valor */}
          <td>{r.total_cents === undefined ? '•••' : moneyWithCents(r.total_cents)}</td>
        </tr>)}</tbody>
      </table></div> : <p>Nenhuma reserva recente.</p>}
    </section>}
    {sessions && <section className={`card small ${styles.history}`} aria-label="Sessões recentes"><b>Sessões recentes</b>
      {sessions.length ? <div className="table-wrap" role="region" aria-label="Tabela de sessões recentes" tabIndex={0}><table className="table">
        <thead><tr><th>Jogo</th><th>Console</th><th>Início</th><th>Fim</th><th>Status</th></tr></thead>
        <tbody>{sessions.map((s, i) => <tr key={i}>
          <td>{s.game_title ?? '—'}</td><td>{s.console_name ?? '—'}</td>
          <td>{dateTime(s.contract_starts_at)}</td><td>{dateTime(s.contract_ends_at)}</td><td>{SESSION_STATUS[s.status] ?? s.status}</td>
        </tr>)}</tbody>
      </table></div> : <p>Nenhuma sessão recente.</p>}
    </section>}
    {payments && <section className="card small" aria-label="Pagamentos recentes"><b>Pagamentos recentes</b>
      {payments.length ? <ul>{payments.map((p, i) => <li key={i}>{PAYMENT_STATUS[p.status] ?? p.status} · {moneyWithCents(p.amount_cents)} · {dateTime(p.created_at)}</li>)}</ul> : <p>Nenhum pagamento recente.</p>}
    </section>}
  </>;
  return <TicketConversation key={id} id={id} audit hidden={hidden} inDialog={inDialog} panel={panel} />;
}
