/**
 * Pure helpers for Card 599: Configurações de recebimento (títulos claros, resumo mascarado no cartão fechado,
 * aviso informativo de destinos diferentes, fluxo "usar a mesma chave para os dois" e 7 linhas com ícone no Stripe).
 */

export const OWNER_PIX_CARD_TITLE = 'Pix para receber aluguel (proprietário)';
export const STREAMER_PIX_CARD_TITLE = 'Pix para receber comissões de cupons (streamer)';
export const SAME_PIX_BADGE_LABEL = 'Mesma chave do aluguel';
export const USE_SAME_PIX_BUTTON_LABEL = 'Usar a mesma chave Pix para os dois';

export const STRIPE_STATUS_LABEL = {
  pending: 'Pendente',
  restricted: 'Restrita',
  active: 'Ativa',
};

/**
 * Keeps an already-open SamePixDialog mounted even if a post-error reload fails (5xx/network)
 * so the user never loses the partial-save notice or the retry button.
 * @param {{
 *   showPix: boolean,
 *   isDual: boolean,
 *   readOnly: boolean,
 *   samePixOpen: boolean,
 *   hasStreamerPixState: boolean,
 * }} input
 * @returns {boolean}
 */
export function shouldRenderSamePixDialog({
  showPix,
  isDual,
  readOnly,
  samePixOpen,
  hasStreamerPixState,
}) {
  return Boolean(showPix && isDual && !readOnly && samePixOpen && hasStreamerPixState);
}

/**
 * Resolves Pix key equality strictly from the server-computed `same_as_owner_pix` boolean.
 * Never compares masked strings (different emails like *.com share the same ••••om suffix).
 * @param {boolean | null | undefined} sameAsOwnerPix
 * @returns {'same' | 'different' | 'unknown'}
 */
export function resolvePixComparison(sameAsOwnerPix) {
  if (sameAsOwnerPix === true) return 'same';
  if (sameAsOwnerPix === false) return 'different';
  return 'unknown';
}

/**
 * Formats the masked owner Pix summary shown on the closed accordion header.
 * @param {{ kind?: string | null, masked?: string | null } | null | undefined} destination
 * @returns {string | null}
 */
export function formatClosedOwnerPixSummary(destination) {
  if (!destination || destination.kind !== 'pix') return null;
  const masked = typeof destination.masked === 'string' ? destination.masked.trim() : '';
  return masked ? `Chave: ${masked}` : null;
}

/**
 * Formats the masked streamer Pix summary shown on the closed accordion header.
 * When it matches the owner's Pix key, displays "Mesma chave do aluguel".
 * @param {{ hasPix?: boolean, maskedDisplay?: string | null, sameAsOwner?: boolean }} input
 * @returns {string | null}
 */
export function formatClosedStreamerPixSummary({ hasPix, maskedDisplay, sameAsOwner = false }) {
  if (!hasPix) return null;
  const display = typeof maskedDisplay === 'string' ? maskedDisplay.trim() : '';
  if (!display) return sameAsOwner ? SAME_PIX_BADGE_LABEL : null;
  return sameAsOwner ? `${display} · ${SAME_PIX_BADGE_LABEL}` : `Chave: ${display}`;
}

/**
 * Builds a non-blocking informative notice using server-side `same_as_owner_pix` (never mask comparison).
 * - `sameAsOwnerPix === true`: keys are verified equal; shows notice only if Stripe bank is also configured.
 * - `sameAsOwnerPix === false`: keys are verified different; shows informative notice.
 * - `sameAsOwnerPix == null` (when both Pix exist): cannot compare; shows neutral notice without affirming equality.
 * @param {{
 *   showPix: boolean,
 *   isDual: boolean,
 *   ownerPixMasked?: string | null,
 *   streamerPixMasked?: string | null,
 *   sameAsOwnerPix?: boolean | null,
 *   stripeEnabled: boolean,
 *   stripeStatus?: 'pending' | 'restricted' | 'active' | null,
 *   stripeBank?: { name?: string | null, last4: string } | null,
 * }} input
 * @returns {string | null}
 */
export function computeDifferentDestinationsNotice({
  showPix,
  isDual,
  ownerPixMasked = null,
  streamerPixMasked = null,
  sameAsOwnerPix = null,
  stripeEnabled,
  stripeStatus = null,
  stripeBank = null,
}) {
  const ownerClean = showPix && typeof ownerPixMasked === 'string' ? ownerPixMasked.trim() : '';
  const streamerClean = typeof streamerPixMasked === 'string' ? streamerPixMasked.trim() : '';
  const hasOwnerPix = Boolean(ownerClean);
  const hasStreamerPix = Boolean(streamerClean);
  const hasStripeDestination = Boolean(stripeEnabled && (stripeStatus === 'active' || stripeBank));

  const bankText = stripeBank && stripeBank.last4
    ? `${stripeBank.name ? stripeBank.name : 'Banco'}, final ****${stripeBank.last4}`
    : null;
  const stripeLabel = bankText
    ? `conta bancária no Stripe (${bankText})`
    : 'conta bancária cadastrada no Stripe';

  const pixComparison = isDual && hasOwnerPix && hasStreamerPix
    ? resolvePixComparison(sameAsOwnerPix)
    : 'incomplete';

  if (pixComparison === 'different') {
    if (hasStripeDestination) {
      return `Você usa destinos diferentes: Pix do aluguel (${ownerClean}), Pix de cupons (${streamerClean}) e ${stripeLabel}. Isso é permitido — cada recebimento usa o seu próprio destino.`;
    }
    return `Você usa chaves Pix diferentes para o aluguel (${ownerClean}) e para as comissões de cupons (${streamerClean}). Isso é permitido — cada recebimento usa o seu próprio destino.`;
  }

  if (pixComparison === 'unknown') {
    if (hasStripeDestination) {
      return `Cada recebimento usa o seu próprio destino: aluguel pelo Pix do proprietário (${ownerClean}), comissões de cupons pelo Pix de streamer (${streamerClean}) e repasses Stripe pela ${stripeLabel}.`;
    }
    return `Cada recebimento usa o seu próprio destino: aluguel pelo Pix do proprietário (${ownerClean}) e comissões de cupons pelo Pix de streamer (${streamerClean}).`;
  }

  if (hasStripeDestination && (hasOwnerPix || hasStreamerPix)) {
    if (pixComparison === 'same') {
      return `Sua chave Pix (${ownerClean}, usada para aluguel e cupons) e a ${stripeLabel} são destinos independentes. Isso é permitido — cada recebimento usa o seu próprio destino.`;
    }
    if (hasOwnerPix && !hasStreamerPix) {
      return `Seu Pix do aluguel (${ownerClean}) e a ${stripeLabel} são destinos independentes. Isso é permitido — cada recebimento usa o seu próprio destino.`;
    }
    if (!hasOwnerPix && hasStreamerPix) {
      return `Seu Pix de cupons (${streamerClean}) e a ${stripeLabel} são destinos independentes. Isso é permitido — cada recebimento usa o seu próprio destino.`;
    }
  }

  return null;
}

/**
 * Builds the ordered list of Stripe registration detail rows (up to 7 approved items),
 * each with its own semantic icon identifier.
 * @param {{
 *   status: 'pending' | 'restricted' | 'active',
 *   name: string | null,
 *   email: string | null,
 *   created_at: string | null,
 *   activated_at: string | null,
 *   bank: { name: string | null, last4: string } | null,
 *   next_payout_at: string,
 * }} data
 * @param {(iso: string) => string} formatDateTime
 */
export function buildStripeAccountDetailRows(data, formatDateTime) {
  const statusLabel = STRIPE_STATUS_LABEL[data.status] ?? data.status;
  const candidates = [
    { id: 'name', icon: 'user', label: 'Nome', value: data.name },
    { id: 'email', icon: 'mail', label: 'E-mail', value: data.email },
    { id: 'status', icon: 'status', label: 'Situação', value: statusLabel },
    { id: 'created_at', icon: 'created', label: 'Conta criada em', value: data.created_at ? formatDateTime(data.created_at) : null },
    { id: 'activated_at', icon: 'activated', label: 'Conta ativa desde', value: data.activated_at ? formatDateTime(data.activated_at) : null },
    { id: 'bank', icon: 'bank', label: 'Banco', value: data.bank ? `${data.bank.name ?? 'Banco'}, final ****${data.bank.last4}` : null },
    {
      id: 'next_payout_at',
      icon: 'next_payout',
      label: 'Próximo repasse previsto',
      value: data.status === 'active' ? formatDateTime(data.next_payout_at) : 'Depois que a conta ficar ativa',
    },
  ];
  return candidates.filter((row) => Boolean(row.value));
}

/**
 * Builds the payload for PUT /owner/payout-destination when saving the shared Pix key.
 * @param {{
 *   pixType: 'cpf' | 'cnpj' | 'email' | 'phone' | 'random',
 *   pixKey: string,
 *   hasPassword: boolean,
 *   currentPassword?: string,
 *   confirmationCode?: string,
 * }} input
 */
export function buildOwnerPixPayload({
  pixType,
  pixKey,
  hasPassword,
  currentPassword = '',
  confirmationCode = '',
}) {
  const apiType = pixType === 'random' ? 'evp' : pixType;
  const trimmed = String(pixKey ?? '').trim();
  const normalizedKey = pixType === 'phone' && !trimmed.startsWith('+')
    ? `+55${trimmed.replace(/\D/g, '')}`
    : trimmed;

  if (hasPassword) {
    return {
      kind: 'pix',
      pix_key_type: apiType,
      pix_key: normalizedKey,
      current_password: String(currentPassword ?? ''),
    };
  }
  return {
    kind: 'pix',
    pix_key_type: apiType,
    pix_key: normalizedKey,
    confirmation_code: String(confirmationCode ?? '').replace(/\D/g, ''),
  };
}

/**
 * Keeps a short plain server reason only when it carries no HTML, secrets, emails or long digit sequences.
 * @param {unknown} raw
 * @returns {string | null}
 */
function safeServerMessage(raw) {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed || trimmed.length > 200) return null;
  if (/<\/?[a-z][\s\S]*>/i.test(trimmed)) return null;
  if (/\b(?:sql|traceback|secret|token|password_hash|destination_enc)\b/i.test(trimmed)) return null;
  if (/[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}/i.test(trimmed)) return null;
  if (/\d{11,}/.test(trimmed)) return null;
  return trimmed;
}

/**
 * Extracts retry_after seconds when present on a 429 error.
 * @param {unknown} err
 * @returns {number | null}
 */
function extractRetryAfter(err) {
  if (!err || typeof err !== 'object') return null;
  const obj = /** @type {Record<string, unknown>} */ (err);
  const data = obj.data && typeof obj.data === 'object' ? /** @type {Record<string, unknown>} */ (obj.data) : null;
  const raw = data?.retry_after ?? obj.retry_after;
  const num = Number(raw);
  if (!Number.isFinite(num) || num <= 0) return null;
  return Math.ceil(num);
}

/**
 * Maps errors from PUT /owner/payout-destination and POST /owner/payout-destination/confirmation
 * to safe PT-BR messages without leaking sensitive data, preserving safe 4xx reasons from the server.
 * @param {unknown} err
 * @returns {{ kind: 'auth' | 'terms' | 'email' | 'validation' | 'rate_limit' | 'password_required' | 'error', text: string, retryAfter?: number, resync?: boolean }}
 */
export function classifyOwnerPixError(err) {
  const obj = err && typeof err === 'object' ? /** @type {Record<string, unknown>} */ (err) : {};
  const code = typeof obj.code === 'string' ? obj.code : '';
  const status = typeof obj.status === 'number' ? obj.status : -1;

  if (code === 'owner_terms_outdated' || code === 'owner_terms_required' || code === 'terms_required') {
    const reason = safeServerMessage(obj.message) ?? safeServerMessage(obj.detail);
    return {
      kind: 'terms',
      text: reason ?? 'Aceite a versão vigente dos termos do proprietário para alterar a chave Pix do aluguel.',
      resync: true,
    };
  }
  if (code === 'email_not_verified') {
    return { kind: 'email', text: 'Confirme seu e-mail antes de alterar a chave Pix do aluguel.' };
  }
  if (code === 'invalid_password') {
    return { kind: 'auth', text: 'Senha atual incorreta.' };
  }
  if (code === 'invalid_confirmation') {
    return { kind: 'auth', text: 'Código inválido, expirado ou já utilizado. Solicite um novo código por e-mail.' };
  }
  if (code === 'password_required') {
    return { kind: 'password_required', text: 'Sua conta já tem senha cadastrada. Confirme sua senha atual para salvar a chave Pix.' };
  }
  if (code === 'invalid_pix_key' || code === 'pix_only') {
    return { kind: 'validation', text: 'Informe uma chave Pix válida (CPF, CNPJ, e-mail, telefone ou chave aleatória).' };
  }
  if (code === 'rate_limited' || status === 429) {
    const retryAfter = extractRetryAfter(err) ?? 900;
    return { kind: 'rate_limit', retryAfter, text: 'Limite de tentativas atingido. Aguarde 15 minutos antes de tentar novamente.' };
  }
  if (code === 'network' || status === 0) {
    return {
      kind: 'error',
      text: 'Sem conexão com o servidor. Verifique sua internet e atualize para conferir se a alteração foi gravada.',
      resync: true,
    };
  }
  if (status >= 400 && status < 500) {
    const reason = safeServerMessage(obj.message) ?? safeServerMessage(obj.detail);
    if (reason) return { kind: 'error', text: reason };
  }
  return {
    kind: 'error',
    text: 'Não foi possível salvar a chave Pix do aluguel agora. Tente novamente.',
    resync: true,
  };
}
