/** Card 593: consulta periódica que falha. Erro que não se resolve sozinho para (0); os demais espaçam até 30 s. */
const PERMANENT = [400, 401, 403, 404, 410, 422];

export function nextPollMs(current: number, base: number, errorStatus: number | null): number {
  if (errorStatus === null) return base;
  if (PERMANENT.includes(errorStatus)) return 0;
  return Math.min(Math.max(current, base) * 2, 30_000);
}
