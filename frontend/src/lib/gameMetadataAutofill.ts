export type TitleMetadataResponse = {
  found: boolean;
  code?: string;
  source?: string;
  external_id?: string;
  title?: string;
  igdb_name?: string;
  slug?: string;
  short_description?: string;
  description?: string;
  cover_url?: string | null;
  banner_url?: string | null;
  trailer_url?: string | null;
  platform_codes?: string[];
  genres?: string[];
  age_rating?: string | null;
  release_date?: string | null;
  requirements?: string;
  source_url?: string | null;
  rights_notice?: string;
  description_language?: string;
  description_translated?: boolean;
  description_translation_failed?: boolean;
  description_notice?: string | null;
};

export const DESCRIPTION_FALLBACK_NOTICE =
  'Não foi possível traduzir a descrição automaticamente. O texto original em inglês foi mantido e pode ser editado abaixo.';

export function descriptionTranslationNotice(meta: TitleMetadataResponse | null | undefined): string | null {
  if (!meta?.description_translation_failed) return null;
  return (meta.description_notice || '').trim() || DESCRIPTION_FALLBACK_NOTICE;
}

export const AUTOFILL_FIELD_KEYS = [
  'slug',
  'short_description',
  'description',
  'cover_url',
  'banner_url',
  'trailer_url',
  'platform_codes',
  'genres',
  'age_rating',
  'release_date',
  'requirements',
] as const;

export type AutofillFieldKey = (typeof AUTOFILL_FIELD_KEYS)[number];

/** Campos comerciais e de duração nunca são preenchidos automaticamente. */
export const NEVER_AUTOFILL_KEYS = new Set<string>([
  'min_minutes',
  'max_minutes',
  'stream_rights_allowed',
  'featured_manual',
  'featured_rank',
  'is_coming_soon',
  'trailer_licensed',
  'image_rights_notes',
]);

export const AUTOFILL_FIELD_LABELS: Record<AutofillFieldKey, string> = {
  slug: 'Slug',
  short_description: 'Frase de destaque',
  description: 'Descrição',
  cover_url: 'Capa',
  banner_url: 'Banner',
  trailer_url: 'Trailer',
  platform_codes: 'Plataformas',
  genres: 'Gêneros',
  age_rating: 'Classificação etária',
  release_date: 'Lançamento',
  requirements: 'Requisitos',
};

const VALID_AGE_RATINGS = new Set(['L', '10', '12', '14', '16', '18']);
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const IGDB_IMAGE_PATH_RE = /^\/igdb\/image\/upload\/[A-Za-z0-9_./-]+$/;
const STORE_IMAGE_HOSTS = new Set([
  'image.api.playstation.com',
  'apollo2.dl.playstation.net',
  'store.playstation.com',
  'gmedia.playstation.com',
]);
const STORE_IMAGE_PATH_RE = /^\/[A-Za-z0-9_./%+-]+$/;
const TRAILER_HOSTS = new Set(['www.youtube.com', 'youtube.com', 'youtu.be']);

export function isValidIgdbImageUrl(raw: unknown): raw is string {
  if (typeof raw !== 'string') return false;
  const trimmed = raw.trim();
  if (!trimmed || trimmed.length > 500) return false;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'https:'
      && parsed.hostname.toLowerCase() === 'images.igdb.com'
      && !parsed.username
      && !parsed.password
      && !parsed.port
      && !parsed.search
      && !parsed.hash
      && IGDB_IMAGE_PATH_RE.test(parsed.pathname)
      && !parsed.pathname.includes('//')
      && !parsed.pathname.split('/').includes('..');
  } catch {
    return false;
  }
}

export function isValidCatalogImageUrl(raw: unknown, source?: string): raw is string {
  if (isValidIgdbImageUrl(raw)) return true;
  if (source !== 'sony_store' && source !== 'mixed' && source !== 'console_detection') return false;
  if (typeof raw !== 'string') return false;
  const trimmed = raw.trim();
  if (!trimmed || trimmed.length > 500 || /[\x00-\x1f\x7f\s]/.test(trimmed)) return false;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'https:'
      && STORE_IMAGE_HOSTS.has(parsed.hostname.toLowerCase())
      && !parsed.username
      && !parsed.password
      && !parsed.port
      && !parsed.hash
      && STORE_IMAGE_PATH_RE.test(parsed.pathname)
      && !parsed.pathname.includes('//')
      && !parsed.pathname.split('/').includes('..');
  } catch {
    return false;
  }
}

export function isValidTrailerUrl(raw: unknown): raw is string {
  if (typeof raw !== 'string') return false;
  const trimmed = raw.trim();
  if (!trimmed || trimmed.length > 500) return false;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'https:'
      && TRAILER_HOSTS.has(parsed.hostname.toLowerCase())
      && !parsed.username
      && !parsed.password;
  } catch {
    return false;
  }
}

function sanitizeSlug(raw: unknown): string {
  if (typeof raw !== 'string') return '';
  return raw
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, '-')
    .replace(/-{2,}/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, 80)
    .replace(/-$/g, '');
}

function sanitizeGenres(raw: unknown): string {
  if (!Array.isArray(raw)) return '';
  const items: string[] = [];
  let total = 0;
  for (const entry of raw) {
    if (typeof entry !== 'string') continue;
    const clean = entry.trim().replace(/\s+/g, ' ');
    if (!clean) continue;
    const add = clean.length + (items.length ? 2 : 0);
    if (total + add > 200) continue;
    items.push(clean);
    total += add;
  }
  return items.join(', ');
}

function sanitizePlatforms(raw: unknown, fallback: string[]): string[] {
  if (!Array.isArray(raw)) return [...fallback];
  const set = new Set(raw.filter((v): v is string => v === 'PS5' || v === 'PS4'));
  const ordered: string[] = [];
  if (set.has('PS5')) ordered.push('PS5');
  if (set.has('PS4')) ordered.push('PS4');
  return ordered.length ? ordered : [...fallback];
}

function sanitizeText(raw: unknown, maxLen: number): string {
  if (typeof raw !== 'string') return '';
  const trimmed = raw.trim();
  return trimmed.length <= maxLen ? trimmed : trimmed.slice(0, maxLen).trimEnd();
}

function extractSanitizedValue(
  key: AutofillFieldKey,
  meta: TitleMetadataResponse,
  emptyGame: Record<string, unknown>,
): unknown {
  switch (key) {
    case 'slug':
      return sanitizeSlug(meta.slug);
    case 'short_description':
      return sanitizeText(meta.short_description, 140);
    case 'description':
      return sanitizeText(meta.description, 5000);
    case 'requirements':
      return sanitizeText(meta.requirements, 500);
    case 'cover_url':
      return isValidCatalogImageUrl(meta.cover_url, meta.source) ? meta.cover_url.trim() : '';
    case 'banner_url':
      return isValidCatalogImageUrl(meta.banner_url, meta.source) ? meta.banner_url.trim() : '';
    case 'trailer_url':
      return isValidTrailerUrl(meta.trailer_url) ? meta.trailer_url.trim() : '';
    case 'platform_codes':
      return sanitizePlatforms(meta.platform_codes, (emptyGame.platform_codes as string[]) ?? ['PS5']);
    case 'genres':
      return sanitizeGenres(meta.genres);
    case 'age_rating':
      return typeof meta.age_rating === 'string' && VALID_AGE_RATINGS.has(meta.age_rating) ? meta.age_rating : '';
    case 'release_date':
      return typeof meta.release_date === 'string' && DATE_RE.test(meta.release_date) ? meta.release_date : '';
  }
}

function sameValue(a: unknown, b: unknown): boolean {
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((v, i) => v === b[i]);
  }
  return a === b;
}

function hasContent(value: unknown): boolean {
  if (Array.isArray(value)) return value.length > 0;
  return typeof value === 'string' ? value.trim().length > 0 : value != null;
}

export function clearAutofilledFields(
  form: Record<string, unknown>,
  autofilledKeys: ReadonlySet<string>,
  manualKeys: ReadonlySet<string>,
  emptyGame: Record<string, unknown>,
): { nextForm: Record<string, unknown>; nextAutofilledKeys: Set<string> } {
  const nextForm = { ...form };
  for (const key of autofilledKeys) {
    if (NEVER_AUTOFILL_KEYS.has(key) || manualKeys.has(key)) continue;
    const base = emptyGame[key];
    nextForm[key] = Array.isArray(base) ? [...base] : base;
  }
  return { nextForm, nextAutofilledKeys: new Set<string>() };
}

export function applyIgdbMetadata(
  form: Record<string, unknown>,
  meta: TitleMetadataResponse,
  manualKeys: ReadonlySet<string>,
  autofilledKeys: ReadonlySet<string>,
  emptyGame: Record<string, unknown>,
  options: { forceOverwriteManual?: boolean } = {},
): {
  nextForm: Record<string, unknown>;
  nextAutofilledKeys: Set<string>;
  nextManualKeys: Set<string>;
  appliedFields: AutofillFieldKey[];
  skippedManualFields: AutofillFieldKey[];
} {
  const force = Boolean(options.forceOverwriteManual);
  const cleared = clearAutofilledFields(form, autofilledKeys, manualKeys, emptyGame);
  const nextForm = { ...cleared.nextForm };
  const nextAutofilledKeys = new Set<string>();
  const nextManualKeys = new Set<string>(manualKeys);
  const appliedFields: AutofillFieldKey[] = [];
  const skippedManualFields: AutofillFieldKey[] = [];

  for (const key of AUTOFILL_FIELD_KEYS) {
    if (NEVER_AUTOFILL_KEYS.has(key)) continue;
    const candidate = extractSanitizedValue(key, meta, emptyGame);
    if (nextManualKeys.has(key) && !force) {
      if (hasContent(candidate) && !sameValue(nextForm[key], candidate)) {
        skippedManualFields.push(key);
      }
      continue;
    }
    nextForm[key] = candidate;
    if (force) nextManualKeys.delete(key);
    const defaultVal = emptyGame[key];
    if (!sameValue(candidate, defaultVal) || hasContent(candidate)) {
      nextAutofilledKeys.add(key);
    }
    if (!sameValue(candidate, defaultVal) && hasContent(candidate)) {
      appliedFields.push(key);
    }
  }

  return {
    nextForm,
    nextAutofilledKeys,
    nextManualKeys,
    appliedFields,
    skippedManualFields,
  };
}

export function formatMetadataError(error: unknown): { kind: 'rate_limited' | 'unconfigured' | 'unavailable'; message: string } {
  if (error && typeof error === 'object') {
    const err = error as { status?: number; code?: string; name?: string };
    if (err.status === 429 || err.code === 'rate_limited' || err.code === 'external_rate_limited') {
      return {
        kind: 'rate_limited',
        message: 'Limite de consultas ao IGDB atingido agora. Aguarde alguns instantes ou continue o cadastro manualmente.',
      };
    }
    if (err.code === 'credentials_missing') {
      return {
        kind: 'unconfigured',
        message: 'Preenchimento automático do IGDB não está configurado neste ambiente. Continue o cadastro manualmente.',
      };
    }
  }
  return {
    kind: 'unavailable',
    message: 'Não foi possível buscar os metadados no IGDB agora. O cadastro manual continua disponível.',
  };
}
