'use client';
import Link from 'next/link';
import { useState } from 'react';
import RequireAuth from '@/components/RequireAuth';
import { Empty, ErrorBox, Modal, PageHeader, Skeleton } from '@/components/ui';
import { toast } from '@/components/Toaster';
import { ApiError, del, post } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useApi } from '@/lib/hooks';
import { dateTime } from '@/lib/format';
import styles from './notifications.module.css';
import { BusyButton } from '@/components/busy/Busy';

type Notification = { id: string; title: string; body: string; link: string | null; read_at: string | null; created_at: string };

const PAGE_SIZE = 10;

/** No site, o botão "Abrir" já leva ao destino: o endereço escrito (usado no e-mail) sai do texto. */
function withoutAddress(body: string): string {
  return body
    .replace(/\s*(?:Acompanhe(?: em)?|Veja(?: no portal do proprietário)?|Detalhes|Painel)\s*:\s*https?:\/\/\S+/g, '')
    .replace(/\s*:\s*https?:\/\/\S+/g, '.');
}

function NotificationCard({ item, onOpen }: { item: Notification; onOpen: (item: Notification) => void }) {
  return (
    <article className={`card ${styles.notification}`} data-unread={!item.read_at}>
      <div className="spread"><span className={styles.heading}><b>{item.title}</b>{!item.read_at && <span className="pill purple">Nova</span>}</span><time className="small dim" dateTime={item.created_at}>{dateTime(item.created_at)}</time></div>
      <p className="muted">{item.link ? withoutAddress(item.body) : item.body}</p>
      {item.link && <Link className="link-purple small" href={item.link} onClick={() => onOpen(item)}>Abrir</Link>}
    </article>
  );
}

function Notificacoes() {
  const { data, error, reload, setData } = useApi<Notification[]>('/me/notifications', 10000);
  const { me, refresh } = useAuth();
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [visible, setVisible] = useState(PAGE_SIZE);

  async function readAll() {
    setBusy(true);
    try {
      await post('/me/notifications/read-all');
      await Promise.all([reload(), refresh()]);
    } catch (e) {
      toast('error', e instanceof ApiError ? e.message : 'Não foi possível marcar as notificações como lidas.');
    } finally {
      setBusy(false);
    }
  }

  async function clear() {
    setBusy(true);
    try {
      await del('/me/notifications');
      setData([]);
      setConfirm(false);
      toast('ok', 'Notificações limpas.');
      await Promise.all([reload(), refresh()]);
    } catch (e) {
      toast('error', e instanceof ApiError ? e.message : 'Não foi possível limpar as notificações.');
    } finally {
      setBusy(false);
    }
  }

  async function open(item: Notification) {
    if (item.read_at) return;
    try {
      await post(`/me/notifications/${item.id}/read`);
      await Promise.all([reload(), refresh()]);
    } catch (e) {
      toast('error', e instanceof ApiError ? e.message : 'Não foi possível marcar a notificação como lida.');
    }
  }

  return (
    <>
      <PageHeader title="Notificações" subtitle="Avisos de fila, pagamentos, sessões e segurança.">
        <div className="row">
          <BusyButton shared className="btn" busy={busy} busyLabel="Marcando…" disabled={busy || (!me?.unread_notifications && !data?.some((item) => !item.read_at))} onClick={readAll}>Marcar todas como lidas</BusyButton>
          <button className="btn danger" disabled={busy || !data?.length} onClick={() => setConfirm(true)}>Limpar notificações</button>
        </div>
      </PageHeader>
      <ErrorBox error={error} onRetry={reload} />
      {data?.length ? <div className="stack">
        {data.slice(0, visible).map((item) => <NotificationCard key={item.id} item={item} onOpen={open} />)}
        {data.length > visible && <button type="button" className={`btn ${styles.more}`} onClick={() => setVisible(visible + PAGE_SIZE)}>Ver mais ({data.length - visible})</button>}
      </div> : !error && (
        data ? <Empty>Nenhuma notificação.</Empty> : <Skeleton h={200} />
      )}
      {confirm && <Modal title="Limpar notificações?" showCloseButton={false} onClose={() => setConfirm(false)}>
        <div className="stack">
          <p>As notificações atuais sairão da sua lista. O histórico ficará disponível para auditoria.</p>
          <div className="row">
            <button className="btn" onClick={() => setConfirm(false)} autoFocus disabled={busy}>Cancelar</button>
            <BusyButton shared className="btn danger" onClick={clear} busy={busy} busyLabel="Limpando…" disabled={busy}>Limpar</BusyButton>
          </div>
        </div>
      </Modal>}
    </>
  );
}
export default function Page() { return <RequireAuth><Notificacoes /></RequireAuth>; }
