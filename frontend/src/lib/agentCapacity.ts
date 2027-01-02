export function recommendedAgents(agents: { id: string; worst_free: number | null; max_simultaneous_consoles: number; linked_consoles: number }[]) {
  const hours = Math.max(0, ...agents.map(agent => agent.worst_free ?? 0));
  const consoles = Math.max(0, ...agents.map(agent => agent.max_simultaneous_consoles - agent.linked_consoles));
  return agents.map(agent => ({
    id: agent.id,
    bestHours: hours > 0 && agent.worst_free === hours,
    mostConsoleSpace: consoles > 0 && agent.max_simultaneous_consoles - agent.linked_consoles === consoles,
  }));
}

export type OfferInterval = { starts_at: string; ends_at: string; consoles: string[] };
export type OfferBand = { start: number; end: number; consoles: string[]; remaining: number; kind: 'idle' | 'free' | 'full' | 'excess' };
export type OfferBandLabels = { track: string; title: string; detail: string };

const HOUR_MS = 60 * 60 * 1000;

/** Formata rótulos claros para cada faixa de oferta de vagas (não são reservas confirmadas). */
export function formatOfferBand(band: OfferBand, capacity: number): OfferBandLabels {
  const hours = (band.end - band.start) / HOUR_MS;
  const compact = hours < 3;
  const offeredCount = band.consoles.length;
  const offeredWord = offeredCount === 1 ? 'console ofertado' : 'consoles ofertados';
  const consolesSuffix = offeredCount > 0 ? ` (${offeredCount} ${offeredWord}: ${band.consoles.join(', ')})` : '';

  if (band.kind === 'idle') {
    const idleWord = band.remaining === 1 ? 'vaga ociosa' : 'vagas ociosas';
    return {
      track: compact ? String(band.remaining) : `Sem oferta (${band.remaining})`,
      title: `Sem console ofertado (${band.remaining} ${idleWord})`,
      detail: `sem console ofertado (${band.remaining} ${idleWord})`,
    };
  }
  if (band.kind === 'excess') {
    const over = -band.remaining;
    return {
      track: compact ? `+${over}` : `+${over} excesso`,
      title: `Excesso de ${over} (${offeredCount}/${capacity} ${offeredWord})`,
      detail: `excesso de ${over} (${offeredCount}/${capacity} ${offeredWord}: ${band.consoles.join(', ')})`,
    };
  }
  if (band.kind === 'full') {
    return {
      track: compact ? '0' : 'Lotado',
      title: `Lotado (${offeredCount}/${capacity} ${offeredWord})`,
      detail: `lotado (${offeredCount}/${capacity} ${offeredWord}: ${band.consoles.join(', ')})`,
    };
  }
  const freeWord = band.remaining === 1 ? 'vaga livre' : 'vagas livres';
  const shortFreeWord = band.remaining === 1 ? 'livre' : 'livres';
  return {
    track: compact ? String(band.remaining) : `${band.remaining} ${shortFreeWord}`,
    title: `${band.remaining} ${freeWord} (${offeredCount} ${offeredWord})`,
    detail: `${band.remaining} ${freeWord}${consolesSuffix}`,
  };
}

/** Intervalos omitidos pela API representam ausência de oferta, somente após a observação. */
export function offerTimeline(intervals: OfferInterval[], capacity: number, start: number, end: number, observedFrom: number): OfferBand[] {
  const bands: OfferBand[] = [];
  let cursor = Math.max(start, observedFrom);
  if (!Number.isFinite(cursor) || !Number.isFinite(end) || cursor >= end) return bands;
  const add = (a: number, b: number, consoles: string[]) => {
    if (a >= b) return;
    const remaining = capacity - consoles.length;
    bands.push({ start: a, end: b, consoles, remaining,
      kind: consoles.length === 0 ? 'idle' : remaining < 0 ? 'excess' : remaining === 0 ? 'full' : 'free' });
  };
  const ordered = intervals.map(item => ({ ...item, start: Date.parse(item.starts_at), end: Date.parse(item.ends_at) }))
    .filter(item => Number.isFinite(item.start) && Number.isFinite(item.end) && item.end > cursor && item.start < end)
    .sort((a, b) => a.start - b.start);
  for (const item of ordered) {
    if (item.start > cursor) add(cursor, Math.min(item.start, end), []);
    add(Math.max(cursor, item.start), Math.min(item.end, end), item.consoles);
    cursor = Math.max(cursor, item.end);
    if (cursor >= end) break;
  }
  add(cursor, end, []);
  return bands;
}

/** Pior oferta por minuto do dia nas datas ofertadas pelo console, no fuso UTC-3. */
export function dailyOfferTimeline(bands: { starts_at: string; ends_at: string; offered: number }[]) {
  const minutes: (number | null)[] = Array(1440).fill(null);
  for (const band of bands) {
    const start = Math.floor(Date.parse(band.starts_at) / 60000) - 180;
    const end = Math.ceil(Date.parse(band.ends_at) / 60000) - 180;
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) continue;
    const count = Math.min(end - start, 1440);
    for (let i = 0; i < count; i++) {
      const minute = ((start + i) % 1440 + 1440) % 1440;
      minutes[minute] = Math.max(minutes[minute] ?? 0, band.offered);
    }
  }
  const result: { start: number; end: number; offered: number }[] = [];
  minutes.forEach((offered, minute) => {
    if (offered === null) return;
    const last = result[result.length - 1];
    if (last && last.end === minute && last.offered === offered) last.end++;
    else result.push({ start: minute, end: minute + 1, offered });
  });
  return result;
}
