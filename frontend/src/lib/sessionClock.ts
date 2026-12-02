/** A sessão encerrada não tem saldo em contagem, mesmo com fim contratual futuro. */
export function sessionSecondsLeft(status: string, contractEndsAt: string, timerAt: number, unavailableSince?: string | null): number {
  if (!['ready', 'active'].includes(status)) return 0;
  const since = unavailableSince ? Date.parse(unavailableSince) : NaN;
  if (Number.isFinite(since)) timerAt = Math.min(timerAt, since);
  return Math.max(0, (Date.parse(contractEndsAt) - timerAt) / 1000);
}
