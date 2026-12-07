export type SessionClockUrgency = 'normal' | 'warn' | 'critical' | 'ended';

/** A sessão encerrada não tem saldo em contagem, mesmo com fim contratual futuro. */
export function sessionSecondsLeft(status: string, contractEndsAt: string, timerAt: number, unavailableSince?: string | null): number {
  if (!['ready', 'active'].includes(status)) return 0;
  const since = unavailableSince ? Date.parse(unavailableSince) : NaN;
  if (Number.isFinite(since)) timerAt = Math.min(timerAt, since);
  return Math.max(0, (Date.parse(contractEndsAt) - timerAt) / 1000);
}

/** Nível visual do relógio da sessão conforme o tempo restante. */
export function sessionClockUrgency(left: number, ended: boolean): SessionClockUrgency {
  if (ended) return 'ended';
  if (left <= 30) return 'critical';
  if (left <= 60) return 'warn';
  return 'normal';
}

/** Aviso de tempo coerente com o cronômetro (sem mensagem regressiva nos últimos 30 s). */
export function sessionTimeWarning(left: number): string {
  if (left <= 30) return '';
  if (left <= 60) return 'Falta menos de 1 minuto.';
  if (left <= 600) return `Faltam menos de ${Math.ceil(left / 60)} minutos.`;
  return '';
}
