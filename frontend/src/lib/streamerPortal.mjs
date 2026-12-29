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
      { id: 'recebimento', label: 'Configurações bancárias' },
      { id: 'suporte', label: 'Suporte' },
    ];
  }
  return [
    { id: 'dashboard', label: profile === 'dual' ? 'Resumo' : 'Resumo aluguel' },
    { id: 'cadastro', label: 'Cadastro' },
    { id: 'recebimento', label: 'Configurações bancárias' },
    { id: 'suporte', label: 'Suporte' },
    { id: 'ajuda', label: 'Ajuda' },
  ];
}

/**
 * Returns the single sidebar entry for the user's portal (or "Alugue seu console" for regular players).
 * @param {{ roles?: string[], isStreamer?: boolean, staff?: boolean, superadmin?: boolean }} input
 * @returns {{ href: string, label: string, kind: 'owner' | 'streamer' | 'dual' | 'cta', also?: string[] } | null}
 */
export function sidebarPortalEntry({ roles = [], isStreamer = false, staff = false, superadmin = false }) {
  if (superadmin) return { href: '/proprietario', label: 'Portal do proprietário', kind: 'owner' };
  if (staff) return null;
  const isOwner = roles.includes('owner');
  if (isOwner && isStreamer) {
    return { href: '/proprietario', label: 'Meu portal', kind: 'dual', also: ['/streamer'] };
  }
  if (isOwner) return { href: '/proprietario', label: 'Portal do proprietário', kind: 'owner' };
  if (isStreamer) return { href: '/streamer', label: 'Portal do streamer', kind: 'streamer' };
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
      totals.aguardando_7_dias_centavos,
      totals.aguardando_24_horas_centavos,
      totals.retido_centavos,
      totals.enviado_centavos,
    ];
    if (vals.some((v) => Number(v) > 0)) return true;
  }
  if (Number(summary.cupom?.usos?.[origin] ?? 0) > 0) return true;
  for (const list of [summary.por_dia, summary.por_jogo, summary.por_situacao]) {
    if (Array.isArray(list) && list.some((item) => item.origem === origin && (Number(item.quantidade) > 0 || Number(item.centavos) > 0))) {
      return true;
    }
  }
  return false;
}

/**
 * Lists origins that carry non-zero data, preserving canonical order (real, teste, indefinida).
 * @param {any} summary
 * @returns {('real' | 'teste' | 'indefinida')[]}
 */
export function availableOrigins(summary) {
  return ORIGINS.filter((origin) => originHasData(summary, origin));
}

/**
 * Picks the active origin to display without ever merging origins together.
 * @param {any} summary
 * @param {'real' | 'teste' | 'indefinida' | null} [current]
 * @returns {'real' | 'teste' | 'indefinida'}
 */
export function pickDefaultOrigin(summary, current = null) {
  const active = availableOrigins(summary);
  if (current && active.includes(current)) return current;
  if (active.length > 0) return active[0];
  return 'real';
}

/**
 * Builds the daily earnings series for a single origin.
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
    const out = [];
    let cursor = de;
    for (let i = 0; i < 400 && cursor <= ate; i += 1) {
      const hit = byDay.get(cursor) ?? { quantidade: 0, centavos: 0 };
      out.push({ day: cursor, ...hit });
      cursor = shiftIsoDate(cursor, 1);
    }
    return out;
  }
  return [...byDay.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([day, val]) => ({ day, ...val }));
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
 * True when there is held value and the user's Stripe test account is enabled but not active.
 * @param {any} summary
 * @param {{ enabled?: boolean, status?: string | null } | null | undefined} stripe
 * @returns {boolean}
 */
export function hasAnyHeldForStripeWarning(summary, stripe) {
  if (!stripe || !stripe.enabled || stripe.status === 'active') return false;
  if (!summary?.totais) return false;
  return ORIGINS.some((origin) => Number(summary.totais[origin]?.retido_centavos ?? 0) > 0);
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
 * @param {any} summary
 * @param {any[]} salesItems
 * @param {any[]} payoutItems
 * @param {(iso?: string | null) => string} formatDateTime
 */
export function buildStreamerPdfTables(summary, salesItems, payoutItems, formatDateTime) {
  const active = availableOrigins(summary);
  const originsToExport = active.length > 0 ? active : ['real'];
  const tables = [];

  for (const origin of originsToExport) {
    const t = summary?.totais?.[origin] ?? {
      disponivel_centavos: 0,
      aguardando_7_dias_centavos: 0,
      aguardando_24_horas_centavos: 0,
      retido_centavos: 0,
      enviado_centavos: 0,
    };
    const label = ORIGIN_LABEL[origin];
    const uses = summary?.cupom?.usos?.[origin] ?? 0;
    tables.push({
      title: `Resumo (${label})`,
      headers: ['Indicador', 'Valor'],
      rows: [
        ['Disponível para o próximo repasse', formatBrl(t.disponivel_centavos)],
        ['Aguardando 7 dias', formatBrl(t.aguardando_7_dias_centavos)],
        ['Aguardando 24 horas', formatBrl(t.aguardando_24_horas_centavos)],
        ['Retido', formatBrl(t.retido_centavos)],
        ['Já enviado', formatBrl(t.enviado_centavos)],
        ['Vendas com cupom', uses],
      ],
    });
  }

  tables.push({
    title: 'Vendas com cupom',
    headers: ['Data', 'Jogo', 'Cupom', 'Origem', 'Comissão', 'Situação', 'Motivo'],
    rows: (Array.isArray(salesItems) ? salesItems : []).map((s) => [
      formatDateTime(s.data),
      s.jogo,
      s.cupom,
      ORIGIN_LABEL[/** @type {keyof typeof ORIGIN_LABEL} */ (s.origem)] ?? s.origem,
      formatBrl(s.comissao_centavos),
      SALE_STATUS_META[/** @type {keyof typeof SALE_STATUS_META} */ (s.situacao)]?.label ?? s.situacao,
      s.motivo ?? '—',
    ]),
  });

  tables.push({
    title: 'Meus repasses dos cupons',
    headers: ['Data', 'Situação', 'Tipo / Lote', 'Origem', 'Enviado', 'Abatido', 'Retido'],
    rows: (Array.isArray(payoutItems) ? payoutItems : []).map((p) => {
      const off = payoutOffsetDisplay(p);
      const batch = p.tipo === 'pix' ? 'Pix manual' : p.lote ? `Lote ${formatDateTime(p.lote)}` : 'Stripe';
      return [
        formatDateTime(p.data),
        p.situacao === 'retido' ? 'Retido' : 'Enviado',
        batch,
        ORIGIN_LABEL[/** @type {keyof typeof ORIGIN_LABEL} */ (p.origem)] ?? p.origem,
        off.sentNote ? `${off.sentLabel} (${off.sentNote})` : off.sentLabel,
        off.sharedLabel ? `${off.offsetLabel} — ${off.sharedLabel}` : off.offsetLabel,
        formatBrl(p.retido_centavos),
      ];
    }),
  });

  return tables;
}
