import { time, timeWithDay } from '@/lib/format';
import styles from './NowAvailability.module.css';

export type NowStatus = {
  state: 'free' | 'busy' | 'off';
  until: string | null;
  started_at: string | null;
  ends_at: string | null;
  slots: string[];
  waiting: number;
};

const earliest = (values: (string | null)[]) => values.filter((v): v is string => !!v).sort((a, b) => Date.parse(a) - Date.parse(b))[0] ?? null;

/** Card 500 (QA): quem está no console agora e quando libera. Um estado por vez e nunca o nome de quem joga. */
export default function NowAvailability({ statuses, now, selected, onNow, onSlot, onQueue }: {
  statuses: NowStatus[];
  now: number;
  /** Início escolhido no formulário (ISO), para marcar o horário. */
  selected: string;
  /** Ausente quando o modo de reserva correspondente está desligado. */
  onNow?: () => void;
  onSlot?: (iso: string) => void;
  onQueue?: () => void;
}) {
  const state = statuses.some((s) => s.state === 'free') ? 'free' : statuses.some((s) => s.state === 'busy') ? 'busy' : 'off';
  const matching = statuses.filter((s) => s.state === state);
  const until = earliest(matching.map((s) => s.until));
  const session = state === 'busy' ? [...matching].sort((a, b) => Date.parse(a.ends_at ?? '') - Date.parse(b.ends_at ?? ''))[0] : undefined;
  const started = Date.parse(session?.started_at ?? '');
  const ends = Date.parse(session?.ends_at ?? '');
  const progress = ends > started ? Math.round(Math.min(100, Math.max(0, ((now - started) / (ends - started)) * 100))) : null;
  const slots = [...new Set(statuses.flatMap((s) => s.slots))].filter((s) => Date.parse(s) > now)
    .sort((a, b) => Date.parse(a) - Date.parse(b)).slice(0, state === 'free' ? 3 : 4);
  const waiting = statuses.reduce((total, s) => total + s.waiting, 0);
  const minutesLeft = until ? Math.max(1, Math.ceil((Date.parse(until) - now) / 60000)) : 0;
  // Sem sessão em andamento (checkout, reserva próxima ou preparação) o console está ocupado, não em uso.
  const title = state === 'free' ? 'Livre agora' : state === 'off' ? 'Fora do ar' : session?.started_at ? 'Em uso agora' : 'Ocupado agora';
  const subtitle = state === 'free' ? 'Pode começar já'
    : !until ? 'Sem horário livre hoje'
      : state === 'busy' ? `Libera às ${time(until)}${minutesLeft <= 180 ? ` (em ${minutesLeft} min)` : ''}` : `Volta às ${timeWithDay(until)}`;
  const chips = [...(state === 'free' && onNow ? [null] : []), ...slots];

  return (
    <section className={`card ${styles.block}`} aria-labelledby="t-agora" data-state={state}>
      <h2 id="t-agora">Quem está jogando e quando libera</h2>
      <div className={styles.panel}>
        <div className={styles.status} role="status">
          <span className={styles.dot} aria-hidden />
          <div><strong>{title}</strong>{progress === null && <span className="small muted">{subtitle}</span>}</div>
        </div>
        {progress !== null && <div>
          <p className={styles.percent}>{progress}% concluída</p>
          <div className={styles.bar} role="progressbar" aria-label="Sessão atual" aria-valuemin={0} aria-valuemax={100} aria-valuenow={progress}><i style={{ width: `${progress}%` }} /></div>
          <p className="small muted">{subtitle}</p>
        </div>}
        {(waiting > 0 || (state === 'busy' && onQueue)) && <div className={styles.queueRow}>
          <span className="small">Fila: <b>{waiting === 0 ? 'ninguém esperando' : `${waiting} ${waiting === 1 ? 'pessoa esperando' : 'pessoas esperando'}`}</b></span>
          {state === 'busy' && onQueue && <button type="button" className={`btn sm ${styles.queue}`} onClick={onQueue}>Entrar na fila</button>}
        </div>}
      </div>
      {chips.length > 0 && <>
        <p className="small muted">{state === 'free' ? 'Comece já ou escolha um horário de hoje:' : 'Próximos horários livres hoje:'}</p>
        <ul className={styles.slots}>
          {chips.map((slot, index) => {
            const label = slot === null ? 'Agora' : time(slot);
            const choose = slot === null ? onNow : onSlot && (() => onSlot(slot));
            return <li key={slot ?? 'agora'}>{choose
              ? <button type="button" className={`btn sm ${styles.slot}${index === 0 ? ` ${styles.next}` : ''}`} aria-pressed={slot !== null && Date.parse(slot) === Date.parse(selected)} onClick={choose}>{label}</button>
              : <span className={styles.slot}>{label}</span>}</li>;
          })}
        </ul>
        {(onNow || onSlot) && <p className="small dim">Toque num horário para preencher a reserva.</p>}
      </>}
    </section>
  );
}
