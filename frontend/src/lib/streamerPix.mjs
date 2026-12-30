/**
 * Pure helpers for Card 597 S2b: cadastro e alteração da chave Pix do streamer.
 * Alinhado ao contrato do PR #882 (GET/PUT /streamer/pix, POST /streamer/pix/confirmation, GET /streamer/access).
 */

export const FORTALEZA_TZ = 'America/Fortaleza';

export const STREAMER_PIX_TYPE_LABEL = {
  cpf: 'CPF',
  cnpj: 'CNPJ',
  email: 'E-mail',
  phone: 'Telefone',
  evp: 'Chave aleatória',
  random: 'Chave aleatória',
};

export const HISTORICAL_PIX_DATE_LABEL = 'Data anterior não registrada';

/**
 * Formats a Pix key type into a user-friendly PT-BR label.
 * @param {string | null | undefined} keyType
 * @returns {string}
 */
export function streamerPixTypeLabel(keyType) {
  if (!keyType) return '';
  return STREAMER_PIX_TYPE_LABEL[String(keyType).toLowerCase()] ?? String(keyType);
}

/**
 * Formats an ISO timestamp strictly as date without time (DD/MM/AAAA) in America/Fortaleza.
 * Returns null when missing or invalid (e.g., historical keys before migration 144).
 * @param {string | null | undefined} iso
 * @returns {string | null}
 */
export function formatStreamerPixDate(iso) {
  if (!iso || typeof iso !== 'string') return null;
  const trimmed = iso.trim();
  if (!trimmed) return null;
  const date = new Date(trimmed);
  if (Number.isNaN(date.getTime())) return null;
  return new Intl.DateTimeFormat('pt-BR', {
    timeZone: FORTALEZA_TZ,
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
  }).format(date);
}

/**
 * Returns the date-only label for a saved streamer Pix key, handling migration 144 null historical dates.
 * @param {string | null | undefined} updatedAt
 * @param {boolean} hasPix
 * @returns {string | null}
 */
export function formatStreamerPixUpdatedLabel(updatedAt, hasPix) {
  if (!hasPix) return null;
  return formatStreamerPixDate(updatedAt) ?? HISTORICAL_PIX_DATE_LABEL;
}

/**
 * Formats masked streamer Pix display with optional type label. Never exposes raw keys.
 * @param {{ has_pix?: boolean | null, pix_masked?: string | null, pix_key_type?: string | null } | null | undefined} pix
 * @returns {string | null}
 */
export function formatStreamerPixDisplay(pix) {
  if (!pix || !pix.has_pix || !pix.pix_masked) return null;
  const type = streamerPixTypeLabel(pix.pix_key_type);
  return type ? `${pix.pix_masked} (${type})` : pix.pix_masked;
}

/**
 * Builds the exact payload expected by PUT /streamer/pix (extra='forbid' on backend).
 * @param {{
 *   pixType: 'cpf' | 'cnpj' | 'email' | 'phone' | 'random',
 *   pixKey: string,
 *   hasPassword: boolean,
 *   currentPassword?: string,
 *   confirmationCode?: string,
 * }} input
 */
export function buildStreamerPixPayload({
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
      pix_key_type: apiType,
      pix_key: normalizedKey,
      current_password: String(currentPassword ?? ''),
    };
  }
  return {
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
 * Maps errors from GET/PUT /streamer/pix and POST /streamer/pix/confirmation to safe PT-BR feedback.
 * @param {unknown} err
 * @returns {{ kind: 'mfa' | 'terms' | 'email' | 'unlinked' | 'validation' | 'auth' | 'rate_limit' | 'error', text: string, retryAfter?: number }}
 */
export function classifyStreamerPixError(err) {
  const obj = err && typeof err === 'object' ? /** @type {Record<string, unknown>} */ (err) : {};
  const code = typeof obj.code === 'string' ? obj.code : '';
  const status = typeof obj.status === 'number' ? obj.status : -1;

  if (code === 'mfa_cooldown') {
    const reason = safeServerMessage(obj.message) ?? safeServerMessage(obj.detail);
    return {
      kind: 'mfa_cooldown',
      text: reason ?? 'Aguarde o prazo de segurança após ativar o MFA para alterar a chave Pix.',
    };
  }
  if (code === 'mfa_required' || code === 'mfa_setup_required') {
    return {
      kind: 'mfa',
      text: 'Ative ou confirme a autenticação em dois fatores para cadastrar ou alterar sua chave Pix.',
    };
  }
  if (code === 'password_required') {
    return {
      kind: 'password_required',
      text: 'Sua conta já tem senha cadastrada. Confirme sua senha atual para cadastrar ou alterar sua chave Pix.',
    };
  }
  if (code === 'terms_required' || code === 'streamer_terms_required') {
    return {
      kind: 'terms',
      text: 'Aceite os termos atuais do streamer para cadastrar ou alterar sua chave Pix.',
    };
  }
  if (code === 'email_not_verified') {
    return {
      kind: 'email',
      text: 'Confirme seu e-mail antes de cadastrar ou alterar sua chave Pix.',
    };
  }
  if (code === 'streamer_not_linked') {
    return {
      kind: 'unlinked',
      text: 'Seu cadastro de streamer está desvinculado ou arquivado e não permite alterar a chave Pix.',
    };
  }
  if (code === 'invalid_pix_key') {
    return {
      kind: 'validation',
      text: 'Informe uma chave Pix válida para o tipo escolhido (CPF, CNPJ, e-mail, telefone ou chave aleatória).',
    };
  }
  if (code === 'invalid_password') {
    return {
      kind: 'auth',
      text: 'Confirme sua senha atual para cadastrar ou alterar sua chave Pix.',
    };
  }
  if (code === 'invalid_confirmation') {
    return {
      kind: 'auth',
      text: 'Código inválido, expirado ou já utilizado. Solicite um novo código por e-mail.',
    };
  }
  if (code === 'rate_limited' || status === 429) {
    const retryAfter = extractRetryAfter(err) ?? 900;
    return {
      kind: 'rate_limit',
      retryAfter,
      text: 'Limite de tentativas atingido. Aguarde 15 minutos antes de tentar novamente.',
    };
  }
  if (code === 'network' || status === 0) {
    return {
      kind: 'error',
      text: 'Sem conexão com o servidor. Verifique sua internet e tente novamente.',
    };
  }
  if (status >= 400 && status < 500) {
    const reason = safeServerMessage(obj.message) ?? safeServerMessage(obj.detail);
    if (reason) return { kind: 'error', text: reason };
  }
  return {
    kind: 'error',
    text: 'Não foi possível concluir a operação da chave Pix agora. Tente novamente.',
  };
}

/**
 * Derives the view state, pill and MFA readiness for the streamer Pix card.
 * @param {{
 *   loading: boolean,
 *   data: { has_pix?: boolean | null, pix_masked?: string | null, pix_key_type?: string | null, updated_at?: string | null } | null | undefined,
 *   error: unknown,
 *   archived?: boolean,
 *   termsPending?: boolean,
 *   emailVerified?: boolean,
 *   mfaEnabled?: boolean,
 *   mfaVerified?: boolean,
 * }} input
 */
export function resolveStreamerPixState({
  loading,
  data,
  error,
  archived = false,
  termsPending = false,
  emailVerified = true,
  mfaEnabled = false,
  mfaVerified = false,
}) {
  const mfaState = mfaEnabled
    ? (mfaVerified ? 'ready' : 'needs_verify')
    : 'needs_setup';

  if (archived) {
    return {
      status: /** @type {const} */ ('unlinked'),
      hasPix: false,
      maskedDisplay: null,
      updatedDateLabel: null,
      mfaState: /** @type {'ready' | 'needs_setup' | 'needs_verify'} */ (mfaState),
      pill: { tone: 'amber', label: 'Indisponível' },
    };
  }

  if (emailVerified === false) {
    return {
      status: /** @type {const} */ ('email_unverified'),
      hasPix: false,
      maskedDisplay: null,
      updatedDateLabel: null,
      mfaState: /** @type {'ready' | 'needs_setup' | 'needs_verify'} */ (mfaState),
      pill: { tone: 'amber', label: 'E-mail pendente' },
    };
  }

  if (termsPending) {
    return {
      status: /** @type {const} */ ('terms_required'),
      hasPix: false,
      maskedDisplay: null,
      updatedDateLabel: null,
      mfaState: /** @type {'ready' | 'needs_setup' | 'needs_verify'} */ (mfaState),
      pill: { tone: 'amber', label: 'Termos pendentes' },
    };
  }

  if (error) {
    const classified = classifyStreamerPixError(error);
    if (classified.kind === 'terms') {
      return {
        status: /** @type {const} */ ('terms_required'),
        hasPix: false,
        maskedDisplay: null,
        updatedDateLabel: null,
        mfaState: /** @type {'ready' | 'needs_setup' | 'needs_verify'} */ (mfaState),
        pill: { tone: 'amber', label: 'Termos pendentes' },
      };
    }
    if (classified.kind === 'email') {
      return {
        status: /** @type {const} */ ('email_unverified'),
        hasPix: false,
        maskedDisplay: null,
        updatedDateLabel: null,
        mfaState: /** @type {'ready' | 'needs_setup' | 'needs_verify'} */ (mfaState),
        pill: { tone: 'amber', label: 'E-mail pendente' },
      };
    }
    if (classified.kind === 'unlinked') {
      return {
        status: /** @type {const} */ ('unlinked'),
        hasPix: false,
        maskedDisplay: null,
        updatedDateLabel: null,
        mfaState: /** @type {'ready' | 'needs_setup' | 'needs_verify'} */ (mfaState),
        pill: { tone: 'amber', label: 'Indisponível' },
      };
    }
    return {
      status: /** @type {const} */ ('error'),
      hasPix: false,
      maskedDisplay: null,
      updatedDateLabel: null,
      mfaState: /** @type {'ready' | 'needs_setup' | 'needs_verify'} */ (mfaState),
      pill: { tone: 'red', label: 'Indisponível' },
    };
  }

  if (loading && !data) {
    return {
      status: /** @type {const} */ ('loading'),
      hasPix: false,
      maskedDisplay: null,
      updatedDateLabel: null,
      mfaState: /** @type {'ready' | 'needs_setup' | 'needs_verify'} */ (mfaState),
      pill: { tone: 'cyan', label: 'Carregando' },
    };
  }

  const hasPix = Boolean(data?.has_pix);
  const maskedDisplay = formatStreamerPixDisplay(data);
  const updatedDateLabel = formatStreamerPixUpdatedLabel(data?.updated_at, hasPix);
  return {
    status: /** @type {const} */ ('ready'),
    hasPix,
    maskedDisplay,
    updatedDateLabel,
    mfaState: /** @type {'ready' | 'needs_setup' | 'needs_verify'} */ (mfaState),
    pill: hasPix ? { tone: 'green', label: 'Cadastrada' } : { tone: 'amber', label: 'Não cadastrada' },
  };
}

/**
 * Computes the unified top summary banner for a pure streamer account in Configurações bancárias.
 * @param {{
 *   pixState: ReturnType<typeof resolveStreamerPixState>,
 *   stripeEnabled: boolean,
 *   stripeStatus?: 'pending' | 'restricted' | 'active' | null,
 *   stripeError?: boolean,
 * }} input
 * @returns {{ kind: 'ok' | 'warn' | 'info', text: string }}
 */
export function computeStreamerOnlySummary({
  pixState,
  stripeEnabled,
  stripeStatus = null,
  stripeError = false,
}) {
  if (pixState.status === 'terms_required') {
    return {
      kind: 'warn',
      text: 'Aceite os termos atuais do streamer para cadastrar sua chave Pix e acompanhar seus recebimentos.',
    };
  }
  if (pixState.status === 'email_unverified') {
    return {
      kind: 'warn',
      text: 'Confirme seu e-mail antes de cadastrar sua chave Pix.',
    };
  }
  if (pixState.status === 'unlinked') {
    return {
      kind: 'warn',
      text: 'Seu cadastro de streamer está desvinculado ou arquivado e não permite alterar a chave Pix.',
    };
  }
  if (pixState.status === 'error') {
    return {
      kind: 'warn',
      text: 'Não foi possível verificar sua chave Pix agora. Use "Tentar novamente" abaixo.',
    };
  }

  const masked = pixState.maskedDisplay;
  if (stripeError) {
    if (pixState.hasPix && masked) {
      return {
        kind: 'warn',
        text: `Atual: Pix · ${masked}. Não foi possível verificar o cadastro adicional de recebimento agora. Use "Tentar novamente" abaixo.`,
      };
    }
    return {
      kind: 'warn',
      text: 'Nenhuma chave Pix cadastrada. Não foi possível verificar o cadastro adicional de recebimento agora.',
    };
  }

  if (!stripeEnabled) {
    if (pixState.hasPix) {
      return {
        kind: 'ok',
        text: masked
          ? `Atual: Pix · ${masked}. Tudo certo para receber suas comissões por Pix.`
          : 'Sua chave Pix está cadastrada. Tudo certo para receber suas comissões por Pix.',
      };
    }
    return {
      kind: 'warn',
      text: 'Nenhuma chave Pix cadastrada. Cadastre sua chave Pix abaixo para receber suas comissões.',
    };
  }

  if (!pixState.hasPix) {
    return {
      kind: 'warn',
      text: 'Passo 1 pendente: cadastre sua chave Pix (obrigatória) e conclua também o cadastro no Stripe de teste.',
    };
  }

  if (stripeStatus === 'active') {
    return {
      kind: 'ok',
      text: masked
        ? `Tudo pronto: chave Pix ativa (${masked}) e cadastro concluído no Stripe de teste.`
        : 'Tudo pronto: chave Pix cadastrada e cadastro concluído no Stripe de teste.',
    };
  }
  if (stripeStatus === 'restricted') {
    return {
      kind: 'warn',
      text: masked
        ? `Passo 1 concluído (Pix ${masked}). Passo 2 restrito: o Stripe ainda pede informações ou está conferindo.`
        : 'Passo 1 concluído. Passo 2 restrito: o Stripe ainda pede informações ou está conferindo.',
    };
  }
  return {
    kind: 'warn',
    text: masked
      ? `Passo 1 concluído (Pix ${masked}). Falta concluir o passo 2: cadastro no Stripe de teste.`
      : 'Passo 1 concluído. Falta concluir o passo 2: cadastro no Stripe de teste.',
  };
}
