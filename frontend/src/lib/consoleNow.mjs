/**
 * Pure filtering and counting helpers for the /admin/agora screen (Card 569b).
 */

export const CONSOLE_NOW_FILTERS = [
  { key: 'todos', label: 'Todos' },
  { key: 'livre', label: 'Livre' },
  { key: 'sessao', label: 'Em sessão' },
  { key: 'preparando', label: 'Preparando' },
  { key: 'limpeza', label: 'Aguardando limpeza' },
  { key: 'manutencao', label: 'Manutenção' },
  { key: 'offline', label: 'Offline' },
  { key: 'desativado', label: 'Desativado' },
  { key: 'falha_aberta', label: 'Falha em aberto' },
];

/**
 * Returns true only when the console currently has an open failure.
 * @param {{ failure?: { open?: boolean } | null } | null | undefined} card
 * @returns {boolean}
 */
export function hasOpenFailure(card) {
  return Boolean(card?.failure?.open);
}

/**
 * Normalizes text for case-insensitive, accent-insensitive search matching.
 * @param {unknown} value
 * @returns {string}
 */
function normalizeText(value) {
  if (typeof value !== 'string') return '';
  return value.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
}

/**
 * Checks whether a console card matches an optional text query.
 * @param {Record<string, unknown>} card
 * @param {string} [query]
 * @returns {boolean}
 */
export function matchesConsoleNowSearch(card, query = '') {
  const needle = normalizeText(query);
  if (!needle) return true;
  const session = card?.session && typeof card.session === 'object' ? /** @type {Record<string, unknown>} */ (card.session) : null;
  const failure = card?.failure && typeof card.failure === 'object' ? /** @type {Record<string, unknown>} */ (card.failure) : null;
  const haystack = [
    card?.name,
    card?.code,
    card?.platform,
    card?.agent_name,
    card?.owner_name,
    session?.game,
    failure?.code,
    failure?.what,
  ].map(normalizeText).join(' ');
  return haystack.includes(needle);
}

/**
 * Checks whether a console card matches the active filter chip.
 * @param {{ state?: string, failure?: { open?: boolean } | null }} card
 * @param {string} filter
 * @returns {boolean}
 */
export function matchesConsoleNowFilter(card, filter) {
  if (filter === 'todos') return true;
  if (filter === 'falha_aberta') return hasOpenFailure(card);
  return card?.state === filter;
}

/**
 * Filters console cards combining the active filter chip and an optional search query.
 * @template {{ state?: string, failure?: { open?: boolean } | null }} T
 * @param {T[]} consoles
 * @param {string} filter
 * @param {string} [query]
 * @returns {T[]}
 */
export function filterConsoleNow(consoles, filter, query = '') {
  if (!Array.isArray(consoles)) return [];
  return consoles.filter((card) => matchesConsoleNowSearch(card, query) && matchesConsoleNowFilter(card, filter));
}

/**
 * Computes badge counts for every filter chip, respecting an optional search query.
 * @param {Array<{ state?: string, failure?: { open?: boolean } | null }>} consoles
 * @param {string} [query]
 * @returns {Record<string, number>}
 */
export function countConsoleNowFilters(consoles, query = '') {
  const matching = Array.isArray(consoles) ? consoles.filter((card) => matchesConsoleNowSearch(card, query)) : [];
  /** @type {Record<string, number>} */
  const counts = {};
  for (const { key } of CONSOLE_NOW_FILTERS) {
    counts[key] = key === 'todos' ? matching.length : matching.filter((card) => matchesConsoleNowFilter(card, key)).length;
  }
  return counts;
}
