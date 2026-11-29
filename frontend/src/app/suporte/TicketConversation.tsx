'use client';

import Link from 'next/link';
import { useState, type FormEvent } from 'react';
import { ArrowLeft, Trash2 } from 'lucide-react';
import StatusPanel from '@/components/StatusPanel';
import { Field, PageHeader, Skeleton } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useApi } from '@/lib/hooks';
import { TICKET_CATEGORY, TICKET_STATUS, dateTime } from '@/lib/format';
import styles from './support.module.css';

type Ticket = {
  subject: string;
  status: string;
  category: string;
  messages: { id: string; body: string; is_staff: boolean; author: string; created_at: string }[];
};

export default function TicketConversation({ id, audit = false, inDialog = false, onDelete }: { id: string; audit?: boolean; inDialog?: boolean; onDelete?: () => void }) {
  const ticketPath = `${audit ? '/admin' : ''}/support/tickets/${id}`;
  const { data, error, reload } = useApi<Ticket>(ticketPath, 15000);
  const { me } = useAuth();
  const [body, setBody] = useState('');
  const [err, setErr] = useState('');
  const [sending, setSending] = useState(false);

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (sending || !body.trim()) return;
    setSending(true);
    setErr('');
    try {
      await post(`${ticketPath}/messages`, { body });
      setBody('');
      void reload();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : 'Não foi possível enviar a resposta.');
    } finally {
      setSending(false);
    }
  }

  const deleteButton = onDelete && (
    <button type="button" className={`btn danger ${styles.dialogButton}`} onClick={onDelete}><Trash2 size={15} aria-hidden /> Excluir</button>
  );
  // Na janela já existe o botão de fechar; só a página precisa de um caminho de volta.
  const back = !inDialog && (
    <Link className={styles.back} href={audit ? '/admin/suporte' : '/suporte'}><ArrowLeft size={16} aria-hidden />{audit ? 'Voltar aos chamados' : 'Voltar ao suporte'}</Link>
  );
  // Uma atualização automática que falha não apaga a conversa que já está na tela.
  if (!data) return <div className="stack">
    {back}
    {error ? <StatusPanel kind="error" title="Não foi possível abrir o chamado"
      actions={<button type="button" className="btn primary" onClick={() => void reload()}>Tentar novamente</button>}>
      <p>{error.message}</p>
    </StatusPanel> : <Skeleton h={200} />}
    {deleteButton && <div>{deleteButton}</div>}
  </div>;
  const subtitle = `${TICKET_CATEGORY[data.category] || data.category} · ${TICKET_STATUS[data.status] || data.status}`;
  return (
    <div className="stack">
      {back}
      {inDialog ? <p className={styles.conversationMeta}>{subtitle}</p> : (
        <PageHeader title={data.subject} subtitle={audit ? `Histórico para auditoria · ${subtitle}` : subtitle} />
      )}
      <div className={inDialog ? styles.conversationScroll : 'stack'} role="region" aria-label="Mensagens do chamado" tabIndex={inDialog ? 0 : undefined}>
        {data.messages.map((message) => (
          <article key={message.id} className={`card ${styles.message}`} data-staff={message.is_staff}>
            <div className="spread small"><b>{message.is_staff ? 'Equipe timedefora' : message.author === me?.username ? 'Você' : message.author}</b><time className="dim" dateTime={message.created_at}>{dateTime(message.created_at)}</time></div>
            <p>{message.body}</p>
          </article>
        ))}
      </div>
      {data.status === 'closed' ? <>
        <StatusPanel kind="info" title="Este chamado está fechado"
          actions={!inDialog && !audit ? <Link className="btn primary" href="/suporte">Abrir novo chamado</Link> : undefined}>
          {!audit && <p>Não é possível responder aqui. Se precisar de ajuda, abra um novo chamado{inDialog ? ' nesta página de suporte' : ''}.</p>}
        </StatusPanel>
        {deleteButton && <div>{deleteButton}</div>}
      </> : (
        <form className="stack" onSubmit={send}>
          <Field label={audit ? 'Adicionar mensagem ao histórico' : 'Responder'} error={err || undefined}><textarea maxLength={5000} rows={3} value={body} onChange={(e) => { setBody(e.target.value); setErr(''); }} /></Field>
          <div className={inDialog ? styles.conversationActions : undefined}>
            {deleteButton}
            <button type="submit" className={`btn primary ${inDialog ? styles.dialogButton : ''}`} disabled={sending || !body.trim()}>{sending ? 'Enviando…' : 'Enviar'}</button>
          </div>
        </form>
      )}
    </div>
  );
}
