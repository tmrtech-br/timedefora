'use client';
import { useParams, useSearchParams } from 'next/navigation';
import { Suspense } from 'react';
import { useAction } from '@/components/admin/common';
import TicketStatus from '@/components/admin/TicketStatus';
import { Skeleton } from '@/components/ui';
import { dateTime } from '@/lib/format';
import styles from '@/app/suporte/support.module.css';
import TicketConversation, { type Ticket } from '@/app/suporte/TicketConversation';

const ACCOUNT_STATUS: Record<string, string> = { active: 'Ativa', suspended: 'Suspensa', pending_verification: 'E-mail não confirmado' };

/** Card 503 (A10): o chamado abre dentro do painel, com os dados do cliente. */
function TicketPage() {
  const { id } = useParams<{ id: string }>();
  const hidden = useSearchParams().get('auditoria') === '1';
  const { run, msg } = useAction();
  const panel = ({ subject, status, client }: Ticket, reload: () => unknown) => <>
    {msg}
    {client && <section className="card small" aria-label="Dados do cliente">
      <b>Cliente</b>
      <dl className={styles.client}>
        <dt>Nome</dt><dd>{client.full_name}</dd>
        <dt>Usuário</dt><dd>{client.username}</dd>
        <dt>E-mail</dt><dd>{client.email}</dd>
        <dt>Conta</dt><dd>{ACCOUNT_STATUS[client.status] ?? client.status} · desde {dateTime(client.created_at)}</dd>
      </dl>
    </section>}
    <div className="row"><span>Status</span><TicketStatus id={id} subject={subject} status={status} run={run} onSaved={reload} /></div>
  </>;
  return <TicketConversation key={id} id={id} audit hidden={hidden} panel={panel} />;
}

export default function Page() {
  return <Suspense fallback={<Skeleton h={200} />}><TicketPage /></Suspense>;
}
