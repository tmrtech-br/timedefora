/** A sessão encerrada não tem saldo em contagem, mesmo com fim contratual futuro. */
export function sessionSecondsLeft(status: string, contractEndsAt: string, timerAt: number): number {
  if (!['ready', 'active'].includes(status)) return 0;
  return Math.max(0, (Date.parse(contractEndsAt) - timerAt) / 1000);
}
