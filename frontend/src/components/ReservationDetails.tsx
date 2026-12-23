import { CalendarClock, CalendarCheck2, Clock3, ListOrdered, Wallet } from 'lucide-react';
import { dateTime, moneyWithCents } from '@/lib/format';
import type { Reservation } from '@/lib/types';
import styles from './ReservationDetails.module.css';

export default function ReservationDetails({ reservation: r }: { reservation: Reservation }) {
  return <section className={`card ${styles.details}`}>
    <dl>
      <div><dt><ListOrdered aria-hidden size={17} />Tipo de reserva</dt><dd>{r.mode === 'queue' ? 'Fila' : 'Horário fixo'}</dd></div>
      <div><dt><CalendarClock aria-hidden size={17} />Início</dt><dd>{dateTime(r.starts_at)}</dd></div>
      <div><dt><CalendarCheck2 aria-hidden size={17} />Fim</dt><dd>{dateTime(r.ends_at)}</dd></div>
      <div><dt><Clock3 aria-hidden size={17} />Tempo contratado</dt><dd>{r.minutes} min</dd></div>
      {r.total_cents !== undefined && <div><dt><Wallet aria-hidden size={17} />Valor</dt><dd>{moneyWithCents(r.total_cents)}</dd></div>}
    </dl>
  </section>;
}
