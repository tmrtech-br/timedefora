/**
 * Pure helpers for the unified payout setup & Stripe test onboarding flow (Card 597 pacote 2b).
 */

export const RESEND_COOLDOWN_SECONDS = 60;

/**
 * Formats remaining countdown seconds in clear Brazilian Portuguese.
 * @param {number} seconds
 * @returns {string}
 */
export function formatCountdown(seconds) {
  const safe = Math.max(0, Math.ceil(Number(seconds) || 0));
  if (safe < 60) return `${safe}s`;
  const mins = Math.floor(safe / 60);
  const rem = safe % 60;
  return rem === 0 ? `${mins} min` : `${mins} min ${rem}s`;
}

/**
 * Extracts server retry_after seconds from an ApiError-like object.
 * @param {unknown} err
 * @returns {number | null}
 */
export function extractRetryAfter(err) {
  if (!err || typeof err !== 'object') return null;
  const obj = /** @type {Record<string, unknown>} */ (err);
  const data = obj.data && typeof obj.data === 'object' ? /** @type {Record<string, unknown>} */ (obj.data) : null;
  const raw = data?.retry_after ?? obj.retry_after;
  const num = Number(raw);
  if (!Number.isFinite(num) || num <= 0) return null;
  return Math.ceil(num);
}

/**
 * Keeps a plain server message only when it is short and contains no HTML or sensitive tokens.
 * @param {unknown} raw
 * @returns {string | null}
 */
function safeServerReason(raw) {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed || trimmed.length > 200) return null;
  if (/<\/?[a-z][\s\S]*>/i.test(trimmed)) return null;
  if (/\b(?:acct_[a-z0-9_]+|sk_(?:test|live)_[a-z0-9_]+|whsec_[a-z0-9_]+|sql|traceback)\b/i.test(trimmed)) return null;
  if (/[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}/i.test(trimmed)) return null;
  if (/\d{11,}/.test(trimmed)) return null;
  return trimmed;
}

/**
 * Maps errors in the Stripe onboarding flow to clear PT-BR toast messages without exposing sensitive data.
 * @param {unknown} err
 * @param {'code' | 'link' | 'sync'} [context='link']
 * @returns {{ kind: 'error' | 'warn' | 'info', text: string, retryAfter?: number, codeError?: string }}
 */
export function stripeToastForError(err, context = 'link') {
  const obj = err && typeof err === 'object' ? /** @type {Record<string, unknown>} */ (err) : {};
  const code = typeof obj.code === 'string' ? obj.code : '';
  const status = typeof obj.status === 'number' ? obj.status : -1;

  if (code === 'network' || status === 0) {
    return {
      kind: 'error',
      text: 'Sem conexão com o servidor. Verifique sua internet e tente novamente.',
    };
  }
  if (code === 'invalid_confirmation') {
    return {
      kind: 'error',
      text: 'Código inválido ou vencido. Confira os 8 dígitos ou peça um novo código.',
      codeError: 'Código inválido ou vencido.',
    };
  }
  if (code === 'email_not_verified') {
    return {
      kind: 'warn',
      text: 'Confirme o seu e-mail antes de continuar com o cadastro no Stripe.',
    };
  }
  if (status === 403) {
    const reason = safeServerReason(obj.message) ?? safeServerReason(obj.detail);
    return {
      kind: 'error',
      text: reason ?? 'Você não tem permissão para concluir esta ação. Atualize a página e tente novamente.',
    };
  }
  if (code === 'rate_limited' || status === 429) {
    const retryAfter = extractRetryAfter(err) ?? 900;
    return {
      kind: 'warn',
      text: `Limite de tentativas atingido. Aguarde ${formatCountdown(retryAfter)} para tentar novamente.`,
      retryAfter,
    };
  }
  if (code === 'stripe_onboarding_changed') {
    return {
      kind: 'warn',
      text: 'A situação do seu cadastro mudou. Atualize a página e tente novamente.',
    };
  }
  if (code === 'stripe_onboarding_done') {
    return {
      kind: 'info',
      text: 'Seu cadastro no Stripe já está concluído.',
    };
  }
  if (code === 'stripe_onboarding_unavailable' || status === 404) {
    return {
      kind: 'warn',
      text: 'O cadastro no Stripe não está disponível para esta conta no momento.',
    };
  }
  if (code === 'stripe_error' || status === 502 || status === 503) {
    return {
      kind: 'error',
      text: context === 'link'
        ? 'Não foi possível falar com o Stripe agora. Peça um novo código para tentar novamente.'
        : 'Não foi possível falar com o Stripe agora. Tente novamente em instantes.',
    };
  }
  return {
    kind: 'error',
    text: 'Não foi possível concluir a operação agora. Tente novamente em instantes.',
  };
}

/**
 * Maps synced Stripe account status to a clear PT-BR toast message.
 * @param {string | null | undefined} status
 * @returns {{ kind: 'ok' | 'warn' | 'info', text: string } | null}
 */
export function stripeToastForSync(status) {
  if (status === 'active') {
    return { kind: 'ok', text: 'Cadastro concluído no Stripe de teste.' };
  }
  if (status === 'restricted') {
    return { kind: 'warn', text: 'Cadastro atualizado: o Stripe ainda pede informações ou está conferindo.' };
  }
  if (status === 'pending') {
    return { kind: 'info', text: 'Cadastro ainda pendente. Continue quando estiver pronto.' };
  }
  return null;
}

/**
 * Validates that a Stripe redirect URL is safe to navigate to.
 * @param {unknown} url
 * @returns {boolean}
 */
export function isSafeStripeRedirect(url) {
  if (typeof url !== 'string') return false;
  const trimmed = url.trim();
  if (!trimmed) return false;
  if (trimmed.startsWith('https://')) return true;
  if (trimmed.startsWith('/') && !trimmed.startsWith('//')) return true;
  return false;
}

/**
 * Attempts to navigate to the hosted Stripe onboarding URL.
 * Falls back to popup/new-tab detection if same-tab navigation is blocked.
 * @param {string} url
 * @param {{ assign?: (target: string) => void, open?: (target: string, name?: string) => unknown }} [handlers]
 * @returns {{ started: boolean, blocked: boolean, invalid: boolean }}
 */
export function openStripeRedirect(url, handlers = {}) {
  if (!isSafeStripeRedirect(url)) {
    return { started: false, blocked: false, invalid: true };
  }
  const assign = handlers.assign;
  const open = handlers.open;
  if (typeof assign === 'function') {
    try {
      assign(url);
      return { started: true, blocked: false, invalid: false };
    } catch {
      // Blocked or disallowed same-tab navigation; try opening in a new tab below.
    }
  }
  if (typeof open === 'function') {
    try {
      const win = open(url, '_blank');
      if (win) {
        try {
          if (typeof win === 'object' && 'opener' in win) {
            /** @type {{ opener: unknown }} */ (win).opener = null;
          }
        } catch { /* cross-origin window */ }
        return { started: true, blocked: false, invalid: false };
      }
      return { started: false, blocked: true, invalid: false };
    } catch {
      return { started: false, blocked: true, invalid: false };
    }
  }
  return { started: false, blocked: true, invalid: false };
}

/**
 * Returns true only when saving Pix will unmount/collapse PayoutForm (so the parent must emit the toast).
 * @param {{ stripeEnabled: boolean, stripeStatus?: 'pending' | 'restricted' | 'active' | null }} input
 * @returns {boolean}
 */
export function shouldToastPixSaved({ stripeEnabled, stripeStatus }) {
  return Boolean(stripeEnabled && stripeStatus !== 'active');
}

/**
 * Keeps the loading skeleton visible until the required payout destination data finishes loading.
 * @param {{
 *   showPix: boolean,
 *   destinationLoading: boolean,
 *   destinationData: unknown,
 *   destinationError: unknown,
 *   stripeData: unknown,
 *   stripeError: unknown,
 * }} input
 * @returns {boolean}
 */
export function shouldShowPayoutSkeleton({
  showPix,
  destinationLoading,
  destinationData,
  destinationError,
  stripeData,
  stripeError,
}) {
  if (!showPix) {
    return !stripeData && !stripeError;
  }
  return Boolean(destinationLoading && destinationData === null && !destinationError);
}

/**
 * Computes the single unified status header and which step holds the primary CTA.
 * @param {{
 *   showPix: boolean,
 *   destination?: { kind: 'pix' | 'bank', masked: string } | null,
 *   stripeEnabled: boolean,
 *   stripeStatus?: 'pending' | 'restricted' | 'active' | null,
 *   pixError?: boolean,
 *   stripeError?: boolean,
 * }} input
 * @returns {{ kind: 'ok' | 'warn' | 'info', text: string, primaryStep: 'pix' | 'stripe' | 'none' }}
 */
export function computePayoutSummary({
  showPix,
  destination,
  stripeEnabled,
  stripeStatus,
  pixError = false,
  stripeError = false,
}) {
  const hasPix = destination?.kind === 'pix';
  const isLegacyBank = destination?.kind === 'bank';

  if (showPix && pixError) {
    if (stripeEnabled && stripeStatus && stripeStatus !== 'active') {
      return {
        kind: 'warn',
        text: 'Não foi possível verificar sua chave Pix agora. Você pode continuar o cadastro no Stripe abaixo ou tentar novamente.',
        primaryStep: 'stripe',
      };
    }
    return {
      kind: 'warn',
      text: 'Não foi possível verificar sua chave Pix agora. Use "Tentar novamente" abaixo.',
      primaryStep: 'none',
    };
  }

  if (stripeError) {
    if (showPix && hasPix && destination) {
      return {
        kind: 'warn',
        text: `Atual: Pix · ${destination.masked}. Não foi possível verificar o cadastro adicional de recebimento agora. Use "Tentar novamente" abaixo.`,
        primaryStep: 'none',
      };
    }
    if (showPix && isLegacyBank && destination) {
      return {
        kind: 'warn',
        text: `Cadastre sua chave Pix (conta bancária anterior ${destination.masked} mantida só para regularização). Não foi possível verificar o cadastro adicional de recebimento agora.`,
        primaryStep: 'pix',
      };
    }
    if (showPix) {
      return {
        kind: 'warn',
        text: 'Nenhuma chave Pix cadastrada. Não foi possível verificar o cadastro adicional de recebimento agora.',
        primaryStep: 'pix',
      };
    }
    return {
      kind: 'warn',
      text: 'Não foi possível verificar o cadastro no Stripe agora. Use "Tentar novamente" abaixo.',
      primaryStep: 'none',
    };
  }

  if (!showPix) {
    if (!stripeEnabled || !stripeStatus) {
      return {
        kind: 'info',
        text: 'Não há cadastro de recebimento pendente para a sua conta.',
        primaryStep: 'none',
      };
    }
    if (stripeStatus === 'active') {
      return {
        kind: 'ok',
        text: 'Ativo: cadastro concluído no Stripe de teste.',
        primaryStep: 'none',
      };
    }
    if (stripeStatus === 'restricted') {
      return {
        kind: 'warn',
        text: 'Restrito: o Stripe ainda pede informações ou está conferindo. O repasse atual por Pix não muda.',
        primaryStep: 'stripe',
      };
    }
    return {
      kind: 'warn',
      text: 'Pendente: falta concluir o cadastro no Stripe de teste. O repasse atual por Pix não muda.',
      primaryStep: 'stripe',
    };
  }

  if (!stripeEnabled) {
    if (hasPix) {
      return {
        kind: 'ok',
        text: `Atual: Pix · ${destination.masked}. Tudo certo para receber seus repasses por Pix.`,
        primaryStep: 'pix',
      };
    }
    if (isLegacyBank) {
      return {
        kind: 'warn',
        text: `Cadastre sua chave Pix. Sua conta bancária anterior (${destination.masked}) foi mantida apenas para regularização; os repasses agora são feitos somente por Pix.`,
        primaryStep: 'pix',
      };
    }
    return {
      kind: 'warn',
      text: 'Nenhuma chave Pix cadastrada. Cadastre sua chave Pix abaixo para receber repasses e liberar a publicação do seu console.',
      primaryStep: 'pix',
    };
  }

  if (!hasPix) {
    return {
      kind: 'warn',
      text: 'Passo 1 pendente: cadastre sua chave Pix (obrigatória) e depois conclua o cadastro no Stripe de teste.',
      primaryStep: 'pix',
    };
  }

  if (stripeStatus === 'active') {
    return {
      kind: 'ok',
      text: `Tudo pronto: chave Pix ativa (${destination.masked}) e cadastro concluído no Stripe de teste.`,
      primaryStep: 'none',
    };
  }

  if (stripeStatus === 'restricted') {
    return {
      kind: 'warn',
      text: `Passo 1 concluído (Pix ${destination.masked}). Passo 2 restrito: o Stripe ainda pede informações ou está conferindo. O repasse atual por Pix não muda.`,
      primaryStep: 'stripe',
    };
  }

  return {
    kind: 'warn',
    text: `Passo 1 concluído (Pix ${destination.masked}). Falta concluir o passo 2: cadastro no Stripe de teste. O repasse atual por Pix não muda.`,
    primaryStep: 'stripe',
  };
}
