'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { CalendarClock, Clock3, Gamepad2, Hash, Hourglass, MonitorPlay, Play, SkipForward } from 'lucide-react';
import QueueList from '@/components/QueueList';
import RequireAuth from '@/components/RequireAuth';
import { BlockError, Empty, Modal, PageHeader, Skeleton } from '@/components/ui';
import { useApi } from '@/lib/hooks';
import { startPolling } from '@/lib/polling';
import { dateTime, time, timeWithDay } from '@/lib/format';
import type { Reservation } from '@/lib/types';
import styles from './queues.module.css';
import { BusyOverlay } from '@/components/busy/Busy';

type QueuedReservation = Reservation & { console_id: string; queue: NonNullable<Reservation['queue']> };

/** Quanto falta, em linguagem de jogador, a partir da estimativa que a fila já traz. */
function estimate(reservation: QueuedReservation) {
  if (reservation.queue.status === 'playing') return `Jogando agora · termina às ${timeWithDay(reservation.ends_at)}`;
  const start = reservation.public_queue?.find((item) => item.is_me && item.position === reservation.queue.position)?.estimated_start_at ?? reservation.starts_at;
  const minutes = Math.round((Date.parse(start) - Date.parse(reservation.server_time)) / 60000);
  const wait = minutes <= 0 ? ' · a qualquer momento' : minutes < 120 ? ` · em cerca de ${minutes} min` : '';
  return `Sua vez por volta de ${timeWithDay(start)}${wait}`;
}

/** Selo de estado da reserva na fila. */
const STATE = {
  playing: { label: 'Jogando', tone: 'green', Icon: Play },
  next: { label: 'Próximo', tone: 'amber', Icon: SkipForward },
  waiting: { label: 'Aguardando', tone: 'purple', Icon: Hourglass },
} as const;

function QueueCard({ reservation, onQueue }: { reservation: QueuedReservation; onQueue: () => void }) {
  const { status, position } = reservation.queue;
  const playing = status === 'playing';
  const { label, tone, Icon } = STATE[status as keyof typeof STATE] ?? STATE.waiting;
  return (
    <li className={`card ${styles.reservation}`} data-state={status}>
      <div className={styles.position}>
        {playing ? <><Gamepad2 aria-hidden size={30} /><span>Agora</span></> : <><span>Posição<span className="sr-only">: </span></span><strong>{position}º</strong></>}
      </div>
      <div className={styles.head}>
        <h2 title={reservation.game.title}>{reservation.game.title}</h2>
        <span className={`pill ${tone}`}><Icon aria-hidden size={13} />{label}</span>
      </div>
      <div className={styles.summary}>
        <div className={styles.estimate}><Clock3 aria-hidden size={18} />{estimate(reservation)}</div>
        <ul className={styles.meta}>
          <li title={reservation.console_name}><MonitorPlay aria-hidden size={15} />{reservation.console_name}</li>
          <li><Hash aria-hidden size={15} />{reservation.code}</li>
          {/* Na fila, o horário já está na linha em destaque: aqui fica só a duração. */}
          <li><CalendarClock aria-hidden size={15} />{reservation.mode === 'queue' ? `${reservation.minutes} min` : `Horário reservado · ${dateTime(reservation.starts_at)}–${time(reservation.ends_at)} · ${reservation.minutes} min`}</li>
        </ul>
      </div>
      <div className={styles.actions}>
        <button type="button" className="btn" aria-haspopup="dialog" onClick={onQueue}>Ver fila do console</button>
        <Link className="btn primary" href={`/sessoes/${reservation.id}`}>{reservation.queue.status === 'playing' ? 'Voltar ao jogo' : 'Sala de espera'}</Link>
      </div>
    </li>
  );
}

function Filas() {
  const { data, error, reload } = useApi<QueuedReservation[]>('/me/queues');
  useEffect(() => startPolling(reload, 30_000), [reload]);
  const [selectedConsole, setSelectedConsole] = useState<string | null>(null);
  const selected = data?.find((reservation) => reservation.console_id === selectedConsole);
  const hasMore = (data?.length ?? 0) > 5;

  return (
    <>
      <PageHeader title="Minhas filas" subtitle="Acompanhe cada reserva pelo código, horário e posição na fila." />
      <BlockError what="as suas filas" error={error} onRetry={reload} />
      <BusyOverlay active={!data && !error} level={2} backOnCancel title="Minhas filas" message="Carregando suas filas…" />
      {!data ? !error && <Skeleton h={200} /> : !data.length ? (
        <Empty>Você não está em nenhuma fila. <Link className="link-purple" href="/jogos">Escolha um jogo</Link> ou <Link className="link-purple" href="/sessoes">consulte suas reservas</Link>.</Empty>
      ) : (
        <div className={styles.scroll} data-scrollable={hasMore} role="region" aria-label="Minhas reservas na fila" tabIndex={hasMore ? 0 : undefined}>
          <ul className={styles.list}>
            {data.map((reservation) => <QueueCard key={reservation.id} reservation={reservation} onQueue={() => { setSelectedConsole(reservation.console_id); void reload(); }} />)}
          </ul>
        </div>
      )}
      {selectedConsole && <Modal title={selected ? `Fila do console · ${selected.console_name}` : 'Fila do console'} onClose={() => setSelectedConsole(null)}>
        <QueueList items={selected?.public_queue || []} maxVisible={5} />
      </Modal>}
    </>
  );
}
export default function Page() { return <RequireAuth><Filas /></RequireAuth>; }
