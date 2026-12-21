'use client';
import { Clock } from 'lucide-react';
import { duration } from '@/lib/format';
import { sessionClockUrgency } from '@/lib/sessionClock';

type SessionClockProps = {
  secondsLeft: number;
  ended: boolean;
  /** Card 475: a sessão vai ser encerrada antes do fim contratado. */
  forced?: boolean;
};

/** Relógio da sessão de jogo com destaque visual progressivo conforme o tempo restante. */
export default function SessionClock({ secondsLeft, ended, forced }: SessionClockProps) {
  const urgency = forced && !ended ? 'critical' : sessionClockUrgency(secondsLeft, ended);
  const formatted = duration(secondsLeft);

  return (
    <div
      className={`session-clock session-clock--${urgency}`}
      data-testid="session-clock"
      data-urgency={urgency}
      role="timer"
      aria-live="polite"
      aria-label={ended ? `Sessão encerrada (${formatted})` : `${forced ? 'Encerra em' : 'Tempo restante'}: ${formatted}`}
    >
      <span className="session-clock-icon" aria-hidden="true">
        <Clock size={18} />
      </span>
      <div className="session-clock-body">
        <span className="session-clock-label">{ended ? 'Sessão encerrada' : forced ? 'Encerra em' : 'Tempo restante'}</span>
        <span className="session-clock-time">{formatted}</span>
      </div>
    </div>
  );
}
