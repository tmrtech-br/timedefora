import {
  applyIgdbMetadata,
  type AutofillFieldKey,
  type TitleMetadataResponse,
} from './gameMetadataAutofill';

export const INSTALLED_GAME_EMPTY_BASE: Record<string, unknown> = {
  slug: '',
  title: '',
  short_description: '',
  description: '',
  cover_url: '',
  banner_url: '',
  trailer_url: '',
  trailer_licensed: false,
  age_rating: '',
  release_date: '',
  requirements: '',
  min_minutes: 10,
  max_minutes: 120,
  featured_manual: false,
  featured_rank: null as number | null,
  image_rights_notes: '',
  stream_rights_allowed: false,
  is_coming_soon: false,
  platform_codes: ['PS5'],
  genres: '',
};

const SLUG_RE = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;

function validHttpUrl(raw: unknown): boolean {
  if (typeof raw !== 'string') return false;
  const trimmed = raw.trim();
  if (!trimmed || trimmed.length > 500) return false;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:';
  } catch {
    return false;
  }
}

export function initialInstalledGameForm(consolePlatform = 'PS5'): Record<string, unknown> {
  const plat = (consolePlatform || 'PS5').trim().toUpperCase() || 'PS5';
  return {
    ...INSTALLED_GAME_EMPTY_BASE,
    platform_codes: [plat],
  };
}

export function applyCodeMetadataToForm(
  form: Record<string, unknown>,
  meta: TitleMetadataResponse,
  manualKeys: ReadonlySet<string>,
  autofilledKeys: ReadonlySet<string>,
  consolePlatform = 'PS5',
  options: { forceOverwriteManual?: boolean } = {},
): {
  nextForm: Record<string, unknown>;
  nextAutofilledKeys: Set<string>;
  nextManualKeys: Set<string>;
  appliedFields: AutofillFieldKey[];
  skippedManualFields: AutofillFieldKey[];
  titleApplied: boolean;
} {
  const baseEmpty = initialInstalledGameForm(consolePlatform);
  const res = applyIgdbMetadata(form, meta, manualKeys, autofilledKeys, baseEmpty, options);
  const nextForm = { ...res.nextForm };
  const nextManualKeys = new Set(res.nextManualKeys);
  const nextAutofilledKeys = new Set(res.nextAutofilledKeys);
  let titleApplied = false;

  const candidateTitle = typeof meta.title === 'string' && meta.title.trim()
    ? meta.title.trim().slice(0, 100)
    : typeof meta.igdb_name === 'string' && meta.igdb_name.trim()
      ? meta.igdb_name.trim().slice(0, 100)
      : '';

  if (candidateTitle && (!nextManualKeys.has('title') || options.forceOverwriteManual)) {
    nextForm.title = candidateTitle;
    if (options.forceOverwriteManual) nextManualKeys.delete('title');
    nextAutofilledKeys.add('title');
    titleApplied = true;
  }

  const plat = (consolePlatform || 'PS5').trim().toUpperCase() || 'PS5';
  const currentPlats = Array.isArray(nextForm.platform_codes)
    ? (nextForm.platform_codes as string[]).filter(Boolean)
    : [];
  if (!currentPlats.includes(plat)) {
    nextForm.platform_codes = [plat, ...currentPlats];
  }

  return {
    nextForm,
    nextAutofilledKeys,
    nextManualKeys,
    appliedFields: res.appliedFields,
    skippedManualFields: res.skippedManualFields,
    titleApplied,
  };
}

export function validateInstalledGameForm(
  form: Record<string, unknown>,
  consolePlatform = 'PS5',
): { valid: boolean; errors: Record<string, string>; missingLabels: string[] } {
  const errors: Record<string, string> = {};
  const missingLabels: string[] = [];

  const title = String(form.title ?? '').trim();
  if (title.length < 2 || title.length > 120) {
    errors.title = 'Informe o título do jogo (2 a 120 caracteres).';
    missingLabels.push('Título');
  }

  const slug = String(form.slug ?? '').trim().toLowerCase();
  if (!slug || slug.length > 100 || !SLUG_RE.test(slug)) {
    errors.slug = 'Informe um slug válido (letras minúsculas, números e hífen).';
    missingLabels.push('Slug');
  }

  const shortDesc = String(form.short_description ?? '').trim();
  if (shortDesc.length < 5) {
    errors.short_description = 'Informe uma frase de destaque (mínimo 5 caracteres).';
    missingLabels.push('Frase de destaque');
  }

  const description = String(form.description ?? '').trim();
  if (description.length < 10) {
    errors.description = 'Informe a descrição do jogo (mínimo 10 caracteres).';
    missingLabels.push('Descrição');
  }

  const coverUrl = String(form.cover_url ?? '').trim();
  if (!validHttpUrl(coverUrl)) {
    errors.cover_url = 'Informe uma URL HTTP/HTTPS válida para a capa.';
    missingLabels.push('Capa');
  }

  const genres = String(form.genres ?? '')
    .split(',')
    .map((g) => g.trim())
    .filter(Boolean);
  if (genres.length === 0) {
    errors.genres = 'Informe pelo menos um gênero.';
    missingLabels.push('Gêneros');
  }

  const plat = (consolePlatform || 'PS5').trim().toUpperCase() || 'PS5';
  const platforms = Array.isArray(form.platform_codes) ? (form.platform_codes as string[]) : [];
  if (platforms.length === 0 || !platforms.includes(plat)) {
    errors.platform_codes = `Inclua a plataforma ${plat} do console.`;
    missingLabels.push('Plataformas');
  }

  const minMinutes = Number(form.min_minutes);
  const maxMinutes = Number(form.max_minutes);
  if (!Number.isInteger(minMinutes) || !Number.isInteger(maxMinutes) || minMinutes < 10 || maxMinutes < minMinutes) {
    errors.min_minutes = 'Use minutos inteiros (mínimo 10 e máximo maior ou igual ao mínimo).';
    missingLabels.push('Duração');
  }

  return {
    valid: Object.keys(errors).length === 0,
    errors,
    missingLabels,
  };
}

function optionalInt(value: unknown): number | null {
  if (value === '' || value === null || value === undefined) return null;
  if (typeof value === 'string' && value.trim() === '') return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export function buildAdminRegisterPayload(
  code: string,
  form: Record<string, unknown>,
  existingGameId: string,
  consolePlatform = 'PS5',
): Record<string, unknown> {
  if (existingGameId) {
    return { code, game_id: existingGameId };
  }
  const plat = (consolePlatform || 'PS5').trim().toUpperCase() || 'PS5';
  const platforms = Array.isArray(form.platform_codes)
    ? Array.from(new Set([plat, ...(form.platform_codes as string[]).filter(Boolean)]))
    : [plat];
  return {
    code,
    title: String(form.title ?? '').trim(),
    slug: String(form.slug ?? '').trim().toLowerCase(),
    short_description: String(form.short_description ?? '').trim(),
    description: String(form.description ?? '').trim(),
    cover_url: String(form.cover_url ?? '').trim() || null,
    banner_url: String(form.banner_url ?? '').trim() || null,
    trailer_url: String(form.trailer_url ?? '').trim() || null,
    trailer_licensed: Boolean(form.trailer_licensed),
    age_rating: String(form.age_rating ?? '').trim() || null,
    release_date: String(form.release_date ?? '').trim() || null,
    requirements: String(form.requirements ?? '').trim(),
    min_minutes: Number(form.min_minutes),
    max_minutes: Number(form.max_minutes),
    featured_manual: Boolean(form.featured_manual),
    featured_rank: optionalInt(form.featured_rank),
    image_rights_notes: String(form.image_rights_notes ?? '').trim(),
    stream_rights_allowed: Boolean(form.stream_rights_allowed),
    is_coming_soon: Boolean(form.is_coming_soon),
    platform_codes: platforms,
    genres: String(form.genres ?? '')
      .split(',')
      .map((value) => value.trim())
      .filter(Boolean),
  };
}

export function metadataSourceLabel(meta: TitleMetadataResponse): string {
  switch (meta.source) {
    case 'sony_store':
      return 'PlayStation Store';
    case 'mixed':
      return meta.external_id ? `PlayStation Store + IGDB #${meta.external_id}` : 'PlayStation Store + IGDB';
    case 'console_detection':
      return 'Reconhecimento no console';
    default:
      return meta.external_id ? `IGDB #${meta.external_id}` : 'IGDB';
  }
}
