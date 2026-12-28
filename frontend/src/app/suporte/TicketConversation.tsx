'use client';

import Link from 'next/link';
import { useRef, useState, type ChangeEvent, type FormEvent, type ReactNode } from 'react';
import { ArrowLeft, Paperclip, Trash2, X } from 'lucide-react';
import StatusPanel from '@/components/StatusPanel';
import { Field, PageHeader, Skeleton } from '@/components/ui';
import { ApiError, api, post } from '@/lib/api';
import { isStaff, useAuth } from '@/lib/auth';
import { useFeatures } from '@/lib/features';
import { useApi } from '@/lib/hooks';
import { TICKET_CATEGORY, TICKET_STATUS, dateTime } from '@/lib/format';
import styles from './support.module.css';
import { BusyButton } from '@/components/busy/Busy';

type Attachment = { id: string; mime_type: string; size_bytes: number; created_at: string };
export type Ticket = {
  subject: string;
  status: string;
  category: string;
  technical_context?: Record<string, unknown> | null;
  messages: { id: string; body: string; is_staff: boolean; author: string; created_at: string }[];
  attachments?: Attachment[];
  client?: { full_name: string; username: string; email: string; status: string; created_at: string };
  reservations?: { code: string; status: string; starts_at: string; ends_at: string; game_title?: string | null; console_name?: string | null; total_cents?: number }[];
  sessions?: { status: string; contract_starts_at: string; contract_ends_at: string; ended_at: string | null; game_title?: string | null; console_name?: string | null }[];
  payments?: { status: string; amount_cents: number; currency: string; created_at: string }[];
};


export default function TicketConversation({ id, audit = false, panel, hidden = false, inDialog = false, onDelete }: {
  id: string; audit?: boolean; hidden?: boolean; inDialog?: boolean; onDelete?: () => void;
  /** Painel: bloco da equipe (cliente e status) acima da conversa. */
  panel?: (ticket: Ticket, reload: () => unknown) => ReactNode;
}) {
  // na tela do painel só o chamado que o usuário removeu da lista é "histórico"
  const history = audit && (!panel || hidden);
  const ticketPath = `${audit ? '/admin' : ''}/support/tickets/${id}`;
  const { data, error, reload } = useApi<Ticket>(ticketPath, 15000);
  const { me } = useAuth();
  const features = useFeatures();
  const attachmentsEnabled = features?.support_attachments_enabled !== false;
  const [body, setBody] = useState('');
  const [files, setFiles] = useState<File[]>([]);
  const [err, setErr] = useState('');
  const [sending, setSending] = useState(false);
  const [drafting, setDrafting] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  const existingCount = data?.attachments?.length ?? 0;
  const remainingSlots = Math.max(0, 3 - existingCount);

  function onPickFiles(e: ChangeEvent<HTMLInputElement>) {
    const picked = Array.from(e.target.files || []);
    e.target.value = '';
    if (!picked.length) return;
    setErr('');
    const next = [...files];
    for (const f of picked) {
      if (next.length >= remainingSlots) {
        setErr('Cada chamado aceita no máximo 3 imagens.');
        break;
      }
      if (!['image/png', 'image/jpeg', 'image/webp'].includes(f.type)) {
        setErr('Envie apenas imagens PNG, JPEG ou WebP.');
        continue;
      }
      if (f.size > 1024 * 1024) {
        setErr(`A imagem "${f.name}" passa de 1 MB.`);
        continue;
      }
      next.push(f);
    }
    setFiles(next);
  }

  /** MEL-0086 fase 3: a IA só sugere; a equipe lê, edita e envia. */
  async function suggest() {
    setDrafting(true); setErr('');
    try {
      const r = await post<{ content: string }>(`/admin/support/tickets/${id}/ai-draft`);
      setBody(r.content);
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Não foi possível gerar o rascunho agora.');
    }
    setDrafting(false);
  }

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (sending || (!body.trim() && files.length === 0)) return;
    setSending(true);
    setErr('');
    try {
      if (body.trim()) {
        await post(`${ticketPath}/messages`, { body });
      }
      for (const f of files) {
        const fd = new FormData();
        fd.append('file', f);
        await api(`/support/tickets/${id}/attachments`, { method: 'POST', body: fd });
      }
      setBody('');
      setFiles([]);
      void reload();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : 'Não foi possível enviar a resposta.');
    } finally {
      setSending(false);
    }
  }

  const deleteButton = onDelete && (
    <button type="button" className={`btn danger ${styles.dialogButton}`} onClick={onDelete}><Trash2 size={15} aria-hidden /> Remover da lista</button>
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
      {!inDialog && <PageHeader title={data.subject} subtitle={history ? `Histórico para auditoria · ${subtitle}` : subtitle} />}
      {panel?.(data, reload)}
      {(inDialog || deleteButton) && <div className={styles.conversationTop}>
        {inDialog && <p className={styles.conversationMeta}>{subtitle}</p>}
        {deleteButton}
      </div>}
      <div className={inDialog ? styles.conversationScroll : 'stack'} role="region" aria-label="Mensagens do chamado" tabIndex={inDialog ? 0 : undefined}>
        {(audit || isStaff(me)) && data.technical_context && (
          <details className="card small">
            <summary><b>Dados técnicos da sessão</b></summary>
            <pre style={{ margin: '8px 0 0', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', fontSize: '.78rem' }}>
              {JSON.stringify(data.technical_context, null, 2)}
            </pre>
          </details>
        )}
        {data.messages.map((message) => (
          <article key={message.id} className={`card ${styles.message}`} data-staff={message.is_staff}>
            <div className="spread small"><b>{message.is_staff ? 'Equipe timedefora' : message.author === me?.username ? 'Você' : message.author}</b><time className="dim" dateTime={message.created_at}>{dateTime(message.created_at)}</time></div>
            <p>{message.body}</p>
          </article>
        ))}
        {data.attachments && data.attachments.length > 0 && (
          <div className="card small stack" aria-label="Anexos do chamado">
            <b>Anexos ({data.attachments.length}/3)</b>
            <div className="row" style={{ flexWrap: 'wrap', gap: 8 }}>
              {data.attachments.map((att, idx) => (
                <a key={att.id} href={`/api/support/attachments/${att.id}`} target="_blank" rel="noopener noreferrer" className="btn sm">
                  Imagem {idx + 1} ({Math.max(1, Math.round(att.size_bytes / 1024))} KB)
                </a>
              ))}
            </div>
          </div>
        )}
      </div>
      {data.status === 'closed' ? <>
        <StatusPanel kind="info" title="Este chamado está fechado"
          actions={!inDialog && !audit ? <Link className="btn primary" href="/suporte">Abrir novo chamado</Link> : undefined}>
          {!audit && <p>Não é possível responder aqui. Se precisar de ajuda, abra um novo chamado{inDialog ? ' nesta página de suporte' : ''}.</p>}
        </StatusPanel>
      </> : (
        <form className="stack" onSubmit={send}>
          <Field label={history ? 'Adicionar mensagem ao histórico' : 'Responder'} error={err || undefined}><textarea maxLength={5000} rows={3} value={body} onChange={(e) => { setBody(e.target.value); setErr(''); }} /></Field>
          {audit && <div><BusyButton className="btn sm" busy={drafting} busyLabel="Gerando rascunho…" disabled={drafting || sending} onClick={() => void suggest()}>Sugerir resposta (IA)</BusyButton>
            <span className="small muted"> A IA só sugere; revise antes de enviar.</span></div>}
          {attachmentsEnabled && remainingSlots > 0 && (
            <div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>
              <input ref={fileInput} type="file" accept="image/png,image/jpeg,image/webp" multiple hidden onChange={onPickFiles} aria-label="Anexar imagens" />
              <button type="button" className="btn sm" disabled={sending || files.length >= remainingSlots} onClick={() => fileInput.current?.click()}>
                <Paperclip size={14} aria-hidden /> Anexar imagem ({existingCount + files.length}/3, até 1 MB)
              </button>
              {files.map((f, idx) => (
                <span key={`${f.name}-${idx}`} className="pill">
                  {f.name} <button type="button" aria-label={`Remover ${f.name}`} onClick={() => setFiles(files.filter((_, i) => i !== idx))} style={{ border: 0, background: 'none', cursor: 'pointer' }}><X size={12} /></button>
                </span>
              ))}
            </div>
          )}
          <div className={inDialog ? styles.conversationActions : undefined}>
            <BusyButton type="submit" className={`btn primary ${inDialog ? styles.dialogButton : ''}`} busy={sending} busyLabel="Enviando…" disabled={sending || (!body.trim() && files.length === 0)}>Enviar</BusyButton>
          </div>
        </form>
      )}
    </div>
  );
}
