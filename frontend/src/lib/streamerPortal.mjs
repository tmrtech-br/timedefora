/**
 * Pure helpers for Card 597 S3 + S4 (portal do streamer, menus por perfil e dashboard de cupons).
 * Zero cross-origin summation: real, teste e indefinida permanecem estritamente separados.
 */

export const ORIGINS = /** @type {const} */ (['real', 'teste', 'indefinida']);

export const ORIGIN_LABEL = {
  real: 'Real',
  teste: 'Teste',
  indefinida: 'Origem indefinida',
};

export const SALE_STATUS_META = {
  enviada: { label: 'Enviada', pill: 'cyan', color: '#2f8dff' },
  liberada: { label: 'Liberada', pill: 'green', color: '#2fe07c' },
  retida: { label: 'Retida', pill: 'amber', color: '#ffbf3c' },
  cancelada: { label: 'Cancelada', pill: 'red', color: '#ff4b5c' },
};

const PIX_KEY_LABELS = {
  cpf: 'CPF',
  cnpj: 'CNPJ',
  email: 'E-mail',
  phone: 'Telefone',
  evp: 'Chave aleatória',
  random: 'Chave aleatória',
};

const MAX_DAILY_POINTS = 400;

/**
 * Resolves the portal profile for the current session.
 * @param {{ roles?: string[], isStreamer?: boolean, staff?: boolean, superadmin?: boolean }} input
 * @returns {'staff' | 'owner' | 'streamer' | 'dual' | 'none'}
 */
export function resolvePortalProfile({ roles = [], isStreamer = false, staff = false, superadmin = false }) {
  if (superadmin) return 'owner';
  if (staff) return 'staff';
  const isOwner = roles.includes('owner');
  if (isOwner && isStreamer) return 'dual';
  if (isOwner) return 'owner';
  if (isStreamer) return 'streamer';
  return 'none';
}

/**
 * Returns the exact menu entries for each portal profile per owner approval.
 * @param {'owner' | 'streamer' | 'dual'} profile
 * @returns {{ id: 'dashboard' | 'cadastro' | 'recebimento' | 'suporte' | 'ajuda', label: string }[]}
 */
export function portalMenuItems(profile) {
  if (profile === 'streamer') {
    return [
      { id: 'dashboard', label: 'Resumo cupons' },
      { id: 'retido', label: 'Valor retido' },
      { id: 'recebimento', label: 'Configurações de recebimento' },
      { id: 'suporte', label: 'Suporte' },
    ];
  }
  return [
    { id: 'dashboard', label: profile === 'dual' ? 'Resumo' : 'Resumo aluguel' },
    { id: 'cadastro', label: 'Cadastro' },
    { id: 'retido', label: 'Valor retido' },
    { id: 'recebimento', label: 'Configurações de recebimento' },
    { id: 'suporte', label: 'Suporte' },
    { id: 'ajuda', label: 'Ajuda' },
  ];
}

/**
 * Card 667: item de menu do termo de cada papel que a pessoa tem.
 * @param {{ owner?: boolean, streamer?: boolean, pending?: { owner?: boolean, streamer?: boolean } }} input
 * @returns {{ id: 'termo-streamer' | 'termo-proprietario', label: string, role: 'owner' | 'streamer', pending: boolean }[]}
 */
export function termMenuItems({ owner = false, streamer = false, pending = {} }) {
  /** @type {ReturnType<typeof termMenuItems>} */
  const items = [];
  if (streamer) items.push({ id: 'termo-streamer', label: 'Termo do Streamer', role: 'streamer', pending: !!pending.streamer });
  if (owner) items.push({ id: 'termo-proprietario', label: 'Termo do Proprietário', role: 'owner', pending: !!pending.owner });
  return items;
}

/**
 * Card 667: aba que a tela mostra. Termo de papel que a pessoa não tem e "Valor retido" sem o recurso caem no Resumo.
 * @template {string} T
 * @param {T} tab
 * @param {{ id: string }[]} termItems
 * @param {boolean} hasRetained
 * @returns {T | 'dashboard'}
 */
export function shownTab(tab, termItems, hasRetained) {
  const missingTerm = tab.startsWith('termo-') && !termItems.some((item) => item.id === tab);
  return missingTerm || (tab === 'retido' && !hasRetained) ? 'dashboard' : tab;
}

/** Card 656: a API antiga não tem a rota; só vale a resposta completa. */
export function isRetainedData(data) {
  return Boolean(data && data.totais && Array.isArray(data.itens));
}

/** Card 656: o item "Valor retido" só existe quando a API informa o recurso. */
export function visibleMenuItems(items, hasRetained) {
  return hasRetained ? items : items.filter((item) => item.id !== 'retido');
}

/**
 * Returns the single sidebar entry for the user's portal (or "Alugue seu console" for regular players).
 * When `streamerPending` is true for a non-owner client, returns null so "Alugue seu console" does not flicker.
 * @param {{ roles?: string[], isStreamer?: boolean, staff?: boolean, superadmin?: boolean, streamerPending?: boolean }} input
 * @returns {{ href: string, label: string, kind: 'owner' | 'streamer' | 'dual' | 'cta', also?: string[] } | null}
 */
export function sidebarPortalEntry({
  roles = [],
  isStreamer = false,
  staff = false,
  superadmin = false,
  streamerPending = false,
}) {
  if (superadmin) return { href: '/proprietario', label: 'Portal do proprietário', kind: 'owner' };
  if (staff) return null;
  const isOwner = roles.includes('owner');
  if (isOwner && isStreamer) {
    return { href: '/proprietario', label: 'Meu portal', kind: 'dual', also: ['/streamer'] };
  }
  if (isOwner) return { href: '/proprietario', label: 'Portal do proprietário', kind: 'owner' };
  if (isStreamer) return { href: '/streamer', label: 'Portal do streamer', kind: 'streamer' };
  if (streamerPending) return null;
  return { href: '/alugue-seu-console', label: 'Alugue seu console', kind: 'cta' };
}

/**
 * Formats a Date as YYYY-MM-DD in America/Fortaleza (UTC-3, no DST).
 * @param {Date} date
 * @returns {string}
 */
export function fortalezaIsoDate(date = new Date()) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'America/Fortaleza',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).formatToParts(date);
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  return `${map.year}-${map.month}-${map.day}`;
}

/**
 * Shifts an ISO date (YYYY-MM-DD) by a delta in calendar days.
 * @param {string} iso
 * @param {number} days
 * @returns {string}
 */
export function shiftIsoDate(iso, days) {
  const [y, m, d] = iso.split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d + days, 12, 0, 0));
  return dt.toISOString().slice(0, 10);
}

/**
 * Returns the inclusive number of calendar days between two YYYY-MM-DD dates.
 * @param {string} de
 * @param {string} ate
 * @returns {number}
 */
function daysSpanInclusive(de, ate) {
  if (!de || !ate || de > ate) return 0;
  const start = Date.parse(`${de}T12:00:00Z`);
  const end = Date.parse(`${ate}T12:00:00Z`);
  if (Number.isNaN(start) || Number.isNaN(end)) return 0;
  return Math.floor((end - start) / 86_400_000) + 1;
}

/**
 * Resolves `de` and `ate` ISO dates for a period preset in America/Fortaleza.
 * @param {'30d' | 'this_month' | 'last_month' | 'all' | 'custom'} preset
 * @param {Date} [now]
 * @param {string} [customDe]
 * @param {string} [customAte]
 * @returns {{ de: string, ate: string }}
 */
export function resolvePeriodDates(preset, now = new Date(), customDe = '', customAte = '') {
  if (preset === 'all') return { de: '', ate: '' };
  if (preset === 'custom') return { de: customDe || '', ate: customAte || '' };
  const today = fortalezaIsoDate(now);
  const [year, month] = today.split('-').map(Number);
  if (preset === 'this_month') {
    const start = `${String(year).padStart(4, '0')}-${String(month).padStart(2, '0')}-01`;
    return { de: start, ate: today };
  }
  if (preset === 'last_month') {
    const prevMonthEnd = new Date(Date.UTC(year, month - 1, 0, 12, 0, 0));
    const py = prevMonthEnd.getUTCFullYear();
    const pm = prevMonthEnd.getUTCMonth() + 1;
    const pd = prevMonthEnd.getUTCDate();
    return {
      de: `${String(py).padStart(4, '0')}-${String(pm).padStart(2, '0')}-01`,
      ate: `${String(py).padStart(4, '0')}-${String(pm).padStart(2, '0')}-${String(pd).padStart(2, '0')}`,
    };
  }
  return { de: shiftIsoDate(today, -29), ate: today };
}

/**
 * Returns true if the given origin has any non-zero data in the summary response.
 * @param {any} summary
 * @param {'real' | 'teste' | 'indefinida'} origin
 * @returns {boolean}
 */
export function originHasData(summary, origin) {
  if (!summary || typeof summary !== 'object') return false;
  const totals = summary.totais?.[origin];
  if (totals) {
    const vals = [
      totals.disponivel_centavos,
      totals.disponivel_bruto,
      totals.aguardando_7_dias_centavos,
      totals.aguardando_24_horas_centavos,
      totals.retido_centavos,
      totals.enviado_centavos,
      totals.divida_centavos,
      totals.divida_em_aberto,
    ];
    if (vals.some((v) => Number(v) > 0)) return true;
  }
  if (Number(summary.cupom?.usos?.[origin] ?? 0) > 0) return true;
  for (const list of [summary.por_dia, summary.por_mes, summary.por_jogo, summary.por_situacao]) {
    if (Array.isArray(list) && list.some((item) => item.origem === origin && (Number(item.quantidade) > 0 || Number(item.centavos) > 0))) {
      return true;
    }
  }
  return false;
}

/**
 * Lists origins that carry non-zero data across one or more summary payloads, preserving canonical order.
 * Never sums values across origins.
 * @param {any} summary
 * @param {any} [extraSummary]
 * @returns {('real' | 'teste' | 'indefinida')[]}
 */
export function availableOrigins(summary, extraSummary = null) {
  return ORIGINS.filter((origin) => originHasData(summary, origin) || originHasData(extraSummary, origin));
}

/**
 * Picks the active origin to display without ever merging origins together.
 * @param {any} summary
 * @param {'real' | 'teste' | 'indefinida' | null} [current]
 * @param {any} [extraSummary]
 * @returns {'real' | 'teste' | 'indefinida'}
 */
export function pickDefaultOrigin(summary, current = null, extraSummary = null) {
  const active = availableOrigins(summary, extraSummary);
  if (current && active.includes(current)) return current;
  if (active.length > 0) return active[0];
  return 'real';
}

/**
 * Builds the daily earnings series for a single origin.
 * When `de..ate` exceeds 400 days, slices from the start so the most recent 400 days are always preserved.
 * @param {{ origem: string, dia: string, quantidade: number, centavos: number }[]} porDia
 * @param {'real' | 'teste' | 'indefinida'} origin
 * @param {string} de
 * @param {string} ate
 * @returns {{ day: string, quantidade: number, centavos: number }[]}
 */
export function buildDailySeries(porDia, origin, de = '', ate = '') {
  const filtered = (Array.isArray(porDia) ? porDia : []).filter((row) => row.origem === origin);
  const byDay = new Map();
  for (const row of filtered) {
    const prev = byDay.get(row.dia) ?? { quantidade: 0, centavos: 0 };
    byDay.set(row.dia, {
      quantidade: prev.quantidade + Number(row.quantidade || 0),
      centavos: prev.centavos + Number(row.centavos || 0),
    });
  }
  if (de && ate && de <= ate) {
    const span = daysSpanInclusive(de, ate);
    const start = span > MAX_DAILY_POINTS ? shiftIsoDate(ate, -(MAX_DAILY_POINTS - 1)) : de;
    const out = [];
    let cursor = start;
    for (let i = 0; i < MAX_DAILY_POINTS && cursor <= ate; i += 1) {
      const hit = byDay.get(cursor) ?? { quantidade: 0, centavos: 0 };
      out.push({ day: cursor, ...hit });
      cursor = shiftIsoDate(cursor, 1);
    }
    return out;
  }
  const sorted = [...byDay.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([day, val]) => ({ day, ...val }));
  return sorted.length > MAX_DAILY_POINTS ? sorted.slice(-MAX_DAILY_POINTS) : sorted;
}

/**
 * Builds earnings series for a single origin, automatically switching to monthly (`por_mes`)
 * when the selected range exceeds 400 days so recent data is never truncated.
 * @param {any} summary
 * @param {'real' | 'teste' | 'indefinida'} origin
 * @param {string} [de]
 * @param {string} [ate]
 * @returns {{ mode: 'daily' | 'monthly', points: { key: string, label: string, fullLabel: string, quantidade: number, centavos: number }[] }}
 */
export function buildEarningsSeries(summary, origin, de = '', ate = '') {
  const porDia = Array.isArray(summary?.por_dia) ? summary.por_dia.filter((r) => r.origem === origin) : [];
  const porMes = Array.isArray(summary?.por_mes) ? summary.por_mes.filter((r) => r.origem === origin) : [];
  const explicitSpan = daysSpanInclusive(de, ate);
  let implicitSpan = 0;
  if (!explicitSpan && porDia.length > 1) {
    const days = porDia.map((r) => r.dia).sort();
    implicitSpan = daysSpanInclusive(days[0], days[days.length - 1]);
  }
  const useMonthly = (explicitSpan > MAX_DAILY_POINTS || implicitSpan > MAX_DAILY_POINTS) && porMes.length > 0;
  if (useMonthly) {
    const byMonth = new Map();
    for (const row of porMes) {
      const prev = byMonth.get(row.mes) ?? { quantidade: 0, centavos: 0 };
      byMonth.set(row.mes, {
        quantidade: prev.quantidade + Number(row.quantidade || 0),
        centavos: prev.centavos + Number(row.centavos || 0),
      });
    }
    const points = [...byMonth.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([mes, val]) => {
        const [y, m] = mes.split('-');
        const label = y && m ? `${m}/${y}` : mes;
        return { key: mes, label, fullLabel: label, ...val };
      });
    return { mode: 'monthly', points };
  }
  const daily = buildDailySeries(porDia, origin, de, ate);
  return {
    mode: 'daily',
    points: daily.map((d) => {
      const [y, m, day] = d.day.split('-');
      return {
        key: d.day,
        label: day && m ? `${day}/${m}` : d.day,
        fullLabel: day && m && y ? `${day}/${m}/${y}` : d.day,
        quantidade: d.quantidade,
        centavos: d.centavos,
      };
    }),
  };
}

/**
 * Filters and orders status breakdown for a single origin.
 * @param {{ origem: string, situacao: string, quantidade: number, centavos: number }[]} porSituacao
 * @param {'real' | 'teste' | 'indefinida'} origin
 * @returns {{ key: string, label: string, value: number, cents: number, color: string }[]}
 */
export function groupByStatus(porSituacao, origin) {
  const order = ['enviada', 'liberada', 'retida', 'cancelada'];
  const map = new Map();
  for (const row of Array.isArray(porSituacao) ? porSituacao : []) {
    if (row.origem !== origin) continue;
    const prev = map.get(row.situacao) ?? { value: 0, cents: 0 };
    map.set(row.situacao, {
      value: prev.value + Number(row.quantidade || 0),
      cents: prev.cents + Number(row.centavos || 0),
    });
  }
  return order
    .filter((key) => map.has(key) && map.get(key).value > 0)
    .map((key) => {
      const meta = SALE_STATUS_META[/** @type {keyof typeof SALE_STATUS_META} */ (key)];
      const hit = map.get(key);
      return { key, label: meta.label, value: hit.value, cents: hit.cents, color: meta.color };
    });
}

/**
 * Filters and ranks games by earnings for a single origin.
 * @param {{ origem: string, jogo: string, quantidade: number, centavos: number }[]} porJogo
 * @param {'real' | 'teste' | 'indefinida'} origin
 * @returns {{ label: string, value: number, quantidade: number }[]}
 */
export function groupByGame(porJogo, origin) {
  const map = new Map();
  for (const row of Array.isArray(porJogo) ? porJogo : []) {
    if (row.origem !== origin) continue;
    const prev = map.get(row.jogo) ?? { value: 0, quantidade: 0 };
    map.set(row.jogo, {
      value: prev.value + Number(row.centavos || 0),
      quantidade: prev.quantidade + Number(row.quantidade || 0),
    });
  }
  return [...map.entries()]
    .map(([label, item]) => ({ label, value: item.value, quantidade: item.quantidade }))
    .sort((a, b) => b.value - a.value || b.quantidade - a.quantidade);
}

/**
 * True only when there is held value in `teste` (Stripe test environment) and the user's Stripe account
 * is enabled but not active. Real (Pix) held balances never trigger a Stripe warning.
 * @param {any} summary
 * @param {{ enabled?: boolean, status?: string | null } | null | undefined} stripe
 * @returns {boolean}
 */
export function hasAnyHeldForStripeWarning(summary, stripe) {
  if (!stripe || !stripe.enabled || stripe.status === 'active') return false;
  return Number(summary?.totais?.teste?.retido_centavos ?? 0) > 0;
}

/**
 * Formats basis points (e.g. 1000 -> "10%", 1250 -> "12,5%").
 * @param {number | null | undefined} bps
 * @returns {string}
 */
export function formatCommissionPercent(bps) {
  if (bps == null || !Number.isFinite(Number(bps))) return '—';
  return `${(Number(bps) / 100).toLocaleString('pt-BR', { maximumFractionDigits: 2 })}%`;
}

/**
 * Formats a Pix key type code into a user-friendly PT-BR label.
 * @param {string | null | undefined} keyType
 * @returns {string}
 */
export function pixKeyTypeLabel(keyType) {
  if (!keyType) return '';
  return PIX_KEY_LABELS[String(keyType).toLowerCase()] ?? String(keyType);
}

/**
 * Formats money with cents in PT-BR (always 2 decimal places).
 * @param {number | null | undefined} cents
 * @returns {string}
 */
export function formatBrl(cents) {
  if (cents == null || !Number.isFinite(Number(cents))) return '—';
  return new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' }).format(Number(cents) / 100);
}

/**
 * Formats a date-only string or Fortaleza-midnight timestamp as DD/MM/AAAA without showing a fake 00:00 time.
 * @param {string | null | undefined} iso
 * @returns {string}
 */
export function formatSaleDate(iso) {
  if (!iso) return '—';
  const raw = String(iso).trim();
  const pureDate = /^(\d{4})-(\d{2})-(\d{2})$/.exec(raw);
  if (pureDate) return `${pureDate[3]}/${pureDate[2]}/${pureDate[1]}`;
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return '—';
  return new Intl.DateTimeFormat('pt-BR', {
    timeZone: 'America/Fortaleza',
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
  }).format(parsed);
}

/**
 * Formats payout date: Pix payouts prioritize pure `data_pix` (`YYYY-MM-DD`) and display DD/MM/AAAA
 * without time or timezone day shift; Stripe payouts show full date and time.
 * @param {string | null | undefined} iso
 * @param {'pix' | 'stripe'} tipo
 * @param {(iso?: string | null) => string} formatDateTime
 * @param {string | null | undefined} [dataPix]
 * @returns {string}
 */
export function formatPayoutDate(iso, tipo, formatDateTime, dataPix = null) {
  if (tipo === 'pix') {
    if (dataPix) {
      const pure = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(dataPix).trim());
      if (pure) return `${pure[3]}/${pure[2]}/${pure[1]}`;
    }
    if (!iso) return '—';
    const raw = String(iso).trim();
    const utcMidnight = /^(\d{4})-(\d{2})-(\d{2})(?:T00:00:00(?:\.0+)?(?:Z|\+00:00))?$/.exec(raw);
    if (utcMidnight) return `${utcMidnight[3]}/${utcMidnight[2]}/${utcMidnight[1]}`;
    return formatSaleDate(raw);
  }
  if (!iso) return '—';
  return formatDateTime(iso);
}

/**
 * Returns a structured open-debt notice for a single origin when `divida_em_aberto` (or `divida_centavos`) > 0.
 * Never sums across origins and never attributes shared debt solely to coupons.
 * @param {any} summary
 * @param {'real' | 'teste' | 'indefinida'} origin
 */
export function debtNotice(summary, origin) {
  const totals = summary?.totais?.[origin];
  const cents = Number(totals?.divida_em_aberto ?? totals?.divida_centavos ?? 0);
  if (!Number.isFinite(cents) || cents <= 0) return null;
  const shared = Boolean(summary?.divida_compartilhada);
  const nextBatchOffset = Boolean(summary?.abatimento_proximo_lote ?? true);
  const serverNotice = typeof summary?.aviso_abatimento === 'string' ? summary.aviso_abatimento.trim() : '';
  const originLabel = ORIGIN_LABEL[origin] ?? origin;
  const amountLabel = formatBrl(cents);
  return {
    origin,
    originLabel,
    cents,
    shared,
    nextBatchOffset,
    amountLabel,
    title: shared
      ? `Dívida em aberto (${originLabel}, compartilhada entre aluguel e cupons): ${amountLabel}`
      : `Dívida em aberto (${originLabel}): ${amountLabel}`,
    detail: serverNotice || (shared
      ? 'Este saldo negativo pertence à sua conta (aluguel e cupons juntos) e será abatido automaticamente nos próximos repasses.'
      : 'Este saldo negativo refere-se às suas comissões de cupom e será abatido automaticamente nos próximos repasses.'),
  };
}

/**
 * Formats seconds into a clear PT-BR wait duration for rate-limit messages.
 * @param {number} seconds
 * @returns {string}
 */
function formatWaitDuration(seconds) {
  const safe = Math.max(1, Math.ceil(Number(seconds) || 0));
  if (safe < 60) return `${safe} ${safe === 1 ? 'segundo' : 'segundos'}`;
  const mins = Math.floor(safe / 60);
  const rem = safe % 60;
  if (rem === 0) return `${mins} ${mins === 1 ? 'minuto' : 'minutos'}`;
  return `${mins} min e ${rem}s`;
}

/**
 * Maps export failures (PDF/CSV) to a user-facing message, handling HTTP 429 and Retry-After.
 * @param {unknown} err
 * @param {'PDF' | 'CSV'} [kind='PDF']
 * @returns {{ kind: 'warn' | 'error', text: string, retryAfter: number | null }}
 */
export function formatExportError(err, kind = 'PDF') {
  const obj = err && typeof err === 'object' ? /** @type {Record<string, unknown>} */ (err) : {};
  const status = typeof obj.status === 'number' ? obj.status : -1;
  const code = typeof obj.code === 'string' ? obj.code : '';
  if (status === 429 || code === 'rate_limited') {
    const data = obj.data && typeof obj.data === 'object' ? /** @type {Record<string, unknown>} */ (obj.data) : null;
    const rawRetry = data?.retry_after ?? obj.retry_after;
    const numRetry = Number(rawRetry);
    const retryAfter = Number.isFinite(numRetry) && numRetry > 0 ? Math.ceil(numRetry) : null;
    return {
      kind: 'warn',
      retryAfter,
      text: retryAfter != null
        ? `Muitas solicitações ao exportar ${kind}. Aguarde ${formatWaitDuration(retryAfter)} e tente novamente.`
        : `Muitas solicitações ao exportar ${kind}. Aguarde alguns instantes e tente novamente.`,
    };
  }
  return {
    kind: 'error',
    retryAfter: null,
    text: `Não foi possível gerar o ${kind} agora. Tente novamente.`,
  };
}

/**
 * Formats payout offset display, honoring dual-profile shared offsets without subtracting from coupon gross.
 * @param {{
 *   enviado_centavos: number,
 *   abatido_centavos: number,
 *   liquido_transferencia_centavos: number | null,
 *   abatimento_compartilhado: boolean,
 * }} row
 */
export function payoutOffsetDisplay(row) {
  const shared = Boolean(row.abatimento_compartilhado);
  const offset = Number(row.abatido_centavos || 0);
  if (shared) {
    return {
      sentLabel: formatBrl(row.enviado_centavos),
      sentNote: 'Bruto de cupons',
      offsetLabel: offset > 0 ? formatBrl(offset) : '—',
      sharedLabel: 'Abatido no lote (aluguel e cupons juntos)',
      netLabel: row.liquido_transferencia_centavos != null
        ? `Líquido da transferência combinada: ${formatBrl(row.liquido_transferencia_centavos)}`
        : null,
    };
  }
  return {
    sentLabel: formatBrl(row.enviado_centavos),
    sentNote: null,
    offsetLabel: offset > 0 ? formatBrl(offset) : '—',
    sharedLabel: null,
    netLabel: null,
  };
}

/**
 * Builds PDF report tables strictly keeping real, teste and indefinida separate (never summed).
 * Accepts balanceSummary (unfiltered totals) and periodSummary (filtered charts/uses), plus explicit
 * sales/payouts total counts for transparent completeness labels.
 * @param {{
 *   balanceSummary: any,
 *   periodSummary?: any,
 *   salesItems: any[],
 *   salesTotal?: number,
 *   payoutItems: any[],
 *   payoutsTotal?: number,
 *   formatDateTime: (iso?: string | null) => string,
 * }} input
 */
export function buildStreamerPdfTables({
  balanceSummary,
  periodSummary = null,
  salesItems,
  salesTotal,
  payoutItems,
  payoutsTotal,
  formatDateTime,
}) {
  const active = availableOrigins(balanceSummary, periodSummary);
  const originsToExport = active.length > 0 ? active : ['real'];
  const tables = [];

  for (const origin of originsToExport) {
    const t = balanceSummary?.totais?.[origin] ?? {
      disponivel_centavos: 0,
      aguardando_7_dias_centavos: 0,
      aguardando_24_horas_centavos: 0,
      retido_centavos: 0,
      enviado_centavos: 0,
    };
    const label = ORIGIN_LABEL[origin];
    const uses = (periodSummary ?? balanceSummary)?.cupom?.usos?.[origin] ?? 0;
    const debt = debtNotice(balanceSummary, origin);
    const summaryRows = [
      ['Disponível para o próximo repasse', formatBrl(t.disponivel_bruto ?? t.disponivel_centavos)],
      ['Aguardando 7 dias', formatBrl(t.aguardando_7_dias_centavos)],
      ['Aguardando 24 horas', formatBrl(t.aguardando_24_horas_centavos)],
      ['Retido', formatBrl(t.retido_centavos)],
      ['Já enviado (desde o início)', formatBrl(t.enviado_centavos)],
      ['Vendas com cupom (no período)', uses],
    ];
    if (debt) {
      summaryRows.push([
        debt.shared ? 'Dívida em aberto (compartilhada entre aluguel e cupons)' : 'Dívida em aberto',
        debt.amountLabel,
      ]);
    }
    tables.push({
      title: `Resumo (${label} — saldos atuais)`,
      headers: ['Indicador', 'Valor'],
      rows: summaryRows,
    });
  }

  const safeSales = Array.isArray(salesItems) ? salesItems : [];
  const salesSuffix = salesTotal != null && salesTotal > safeSales.length
    ? ` (${safeSales.length} de ${salesTotal})`
    : '';
  tables.push({
    title: `Vendas com cupom${salesSuffix}`,
    headers: ['Data', 'Jogo', 'Cupom', 'Origem', 'Comissão', 'Situação', 'Motivo'],
    rows: safeSales.map((s) => [
      formatSaleDate(s.data),
      s.jogo,
      s.cupom,
      ORIGIN_LABEL[/** @type {keyof typeof ORIGIN_LABEL} */ (s.origem)] ?? s.origem,
      formatBrl(s.comissao_centavos),
      SALE_STATUS_META[/** @type {keyof typeof SALE_STATUS_META} */ (s.situacao)]?.label ?? s.situacao,
      s.motivo ?? '—',
    ]),
  });

  const safePayouts = Array.isArray(payoutItems) ? payoutItems : [];
  const payoutsSuffix = payoutsTotal != null && payoutsTotal > safePayouts.length
    ? `, ${safePayouts.length} de ${payoutsTotal}`
    : '';
  tables.push({
    title: `Meus repasses dos cupons (sem filtro de período${payoutsSuffix})`,
    headers: ['Data', 'Situação', 'Tipo / Lote', 'Origem', 'Enviado', 'Abatido', 'Retido', 'Revertido'],
    rows: safePayouts.map((p) => {
      const off = payoutOffsetDisplay(p);
      const batch = p.tipo === 'pix' ? 'Pix manual' : p.lote ? `Lote ${formatDateTime(p.lote)}` : 'Stripe';
      const offsetParts = [off.offsetLabel];
      if (off.sharedLabel) offsetParts.push(off.sharedLabel);
      if (off.netLabel) offsetParts.push(off.netLabel);
      const reversed = Number(p.revertido_centavos || 0);
      return [
        formatPayoutDate(p.data, p.tipo, formatDateTime, p.data_pix),
        p.situacao === 'retido' ? 'Retido' : 'Enviado',
        batch,
        ORIGIN_LABEL[/** @type {keyof typeof ORIGIN_LABEL} */ (p.origem)] ?? p.origem,
        off.sentNote ? `${off.sentLabel} (${off.sentNote})` : off.sentLabel,
        offsetParts.join(' — '),
        formatBrl(p.retido_centavos),
        reversed > 0 ? formatBrl(reversed) : '—',
      ];
    }),
  });

  return tables;
}
