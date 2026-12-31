// Cliente HTTP: sempre via /api (mesma origem), envia cookie de sessão e o header CSRF (double-submit).
export const SERVICE_UNAVAILABLE_MESSAGE = 'Serviço temporariamente indisponível. Tente novamente em instantes.';
export const PAYLOAD_TOO_LARGE_MESSAGE = 'O arquivo ou conteúdo enviado excede o tamanho máximo permitido.';
export const AVATAR_PAYLOAD_TOO_LARGE_MESSAGE = 'A imagem tem mais de 2 MB. Escolha uma imagem menor.';

const HTML_START_RE = /^\s*(?:<!doctype\b|<\?xml\b|<!--|<\/?(?:html|head|body|title|meta|link|style|script|div|section|main|header|footer|h[1-6]|p|pre|table|iframe|svg)\b)/i;
const HTML_ERROR_RE = /<!doctype\s+html\b|<\?xml\b|<\s*(?:html|head|body|title|meta|link|style|script|iframe)\b[^>]*>|<\/\s*(?:html|head|body|title|div|p|h[1-6]|span|section|main|pre|table|style|script)\s*>/i;
const GATEWAY_PAYLOAD_TOO_LARGE_RE = /FUNCTION_PAYLOAD_TOO_LARGE|Request Entity Too Large|Payload Too Large/i;
const GATEWAY_INTERNAL_ERROR_RE = /\b(?:FUNCTION_[A-Z0-9_]+|[a-z]{3}\d::[a-z0-9-]{5,})\b/i;

export function looksLikeHtml(value: string): boolean {
  return HTML_START_RE.test(value) || HTML_ERROR_RE.test(value);
}

export function looksLikeGatewayPayloadTooLarge(value: string): boolean {
  return GATEWAY_PAYLOAD_TOO_LARGE_RE.test(value);
}

export function looksLikeInternalGatewayError(value: string): boolean {
  return GATEWAY_INTERNAL_ERROR_RE.test(value);
}

export function safeErrorMessage(error: unknown, fallback = SERVICE_UNAVAILABLE_MESSAGE): string {
  const raw = typeof error === 'string'
    ? error
    : (error && typeof error === 'object' && 'message' in error && typeof (error as { message?: unknown }).message === 'string'
      ? (error as { message: string }).message
      : '');
  const trimmed = raw.trim();
  if (!trimmed) return fallback;
  if (looksLikeGatewayPayloadTooLarge(trimmed)) return PAYLOAD_TOO_LARGE_MESSAGE;
  if (looksLikeHtml(trimmed) || looksLikeInternalGatewayError(trimmed)) return SERVICE_UNAVAILABLE_MESSAGE;
  return trimmed;
}

export class ApiError extends Error {
  status: number;
  code: string;
  fields: Record<string, string>;
  data: Record<string, unknown>;
  constructor(status: number, body: Record<string, unknown>) {
    const rawDetail = typeof body.detail === 'string' ? body.detail.trim() : '';
    const detail = rawDetail
      ? (looksLikeGatewayPayloadTooLarge(rawDetail)
        ? PAYLOAD_TOO_LARGE_MESSAGE
        : (looksLikeHtml(rawDetail) || looksLikeInternalGatewayError(rawDetail) ? SERVICE_UNAVAILABLE_MESSAGE : rawDetail))
      : (status === 413
        ? PAYLOAD_TOO_LARGE_MESSAGE
        : (status >= 500 ? SERVICE_UNAVAILABLE_MESSAGE : 'Não foi possível concluir a operação.'));
    super(detail);
    this.status = status;
    this.code = String(body.code || (status === 413 ? 'payload_too_large' : 'error'));
    this.fields = (body.fields as Record<string, string>) || {};
    this.data = body;
  }
}

const serviceUnavailable = (status: number) => new ApiError(status, {
  code: 'service_unavailable',
  detail: SERVICE_UNAVAILABLE_MESSAGE,
});

const payloadTooLarge = (status: number, pathname: string) => new ApiError(status, {
  code: 'payload_too_large',
  detail: pathname === '/me/avatar' ? AVATAR_PAYLOAD_TOO_LARGE_MESSAGE : PAYLOAD_TOO_LARGE_MESSAGE,
});

function parseRetryAfterSeconds(raw: string | null): number | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (/^\d+$/.test(trimmed)) {
    const secs = Number(trimmed);
    return Number.isFinite(secs) && secs > 0 ? Math.ceil(secs) : null;
  }
  const ts = Date.parse(trimmed);
  if (!Number.isFinite(ts)) return null;
  const diff = Math.ceil((ts - Date.now()) / 1_000);
  return diff > 0 ? diff : null;
}

const rateLimitedError = (retryAfter: number | null, detail?: string) => new ApiError(429, {
  code: 'rate_limited',
  detail: detail || 'Muitas tentativas. Aguarde e tente novamente.',
  ...(retryAfter != null ? { retry_after: retryAfter } : {}),
});

export function csrfToken(): string {
  if (typeof document === 'undefined') return '';
  const m = document.cookie.match(/(?:^|; )lp_csrf=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : '';
}

/** Superadministrador visualizando o portal de um proprietário (somente leitura; o servidor valida). */
let viewOwnerId: string | null = null;
export function setViewOwner(id: string | null) { viewOwnerId = id; }

const psnTemporaryFailure = () => new ApiError(503, {
  code: 'psn_unavailable',
  detail: 'Falha temporária no vínculo PSN. Aguarde um pouco e tente novamente.',
});
const psnRateLimited = () => new ApiError(429, {
  code: 'rate_limited',
  detail: 'Muitas tentativas. Aguarde e tente novamente.',
});
// O servidor continua sendo a autoridade para limitar tentativas.
const psnRetryAt = new Map<string, number>();

export async function api<T = unknown>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (viewOwnerId && path.startsWith('/owner')) headers.set('X-View-Owner', viewOwnerId);
  let body = init.body;
  if (init.json !== undefined) {
    headers.set('Content-Type', 'application/json');
    body = JSON.stringify(init.json);
  }
  const method = (init.method || 'GET').toUpperCase();
  if (method !== 'GET') headers.set('X-CSRF-Token', csrfToken());
  const pathname = path.split('?', 1)[0];
  const psnOperation = /^\/(?:admin|owner)\/psn-accounts\/[^/]+\/(?:app-link\/[^/]+|login\/(?:start|finish))$/.test(pathname)
    ? `${method} ${pathname}` : null;
  if (psnOperation) {
    if (Date.now() < (psnRetryAt.get(psnOperation) ?? 0)) throw psnRateLimited();
    psnRetryAt.delete(psnOperation);
  }
  const timeout = psnOperation ? AbortSignal.timeout(85_000) : undefined;
  const signal = timeout && init.signal ? AbortSignal.any([timeout, init.signal]) : timeout ?? init.signal;
  let res: Response;
  try {
    res = await fetch(`/api${path}`, { ...init, method, headers, body, signal, credentials: 'same-origin', cache: 'no-store' });
  } catch {
    if (psnOperation) throw psnTemporaryFailure();
    throw new ApiError(0, { detail: 'Sem conexão com o servidor. Verifique sua internet.', code: 'network' });
  }
  if (psnOperation) {
    if (res.status === 429) {
      const retryAfter = res.headers.get('Retry-After')?.trim();
      const now = Date.now();
      const retryAt = retryAfter && /^\d+$/.test(retryAfter)
        ? now + Number(retryAfter) * 1_000 : Date.parse(retryAfter ?? '');
      const until = Number.isFinite(retryAt) && retryAt > now ? retryAt : now + 60_000;
      psnRetryAt.set(psnOperation, Math.max(until, psnRetryAt.get(psnOperation) ?? 0));
      throw psnRateLimited();
    }
    const contentType = res.headers.get('Content-Type')?.split(';', 1)[0].trim().toLowerCase();
    if (res.status >= 500 || contentType !== 'application/json') throw psnTemporaryFailure();
    let result: unknown;
    try {
      result = await res.json();
    } catch {
      throw psnTemporaryFailure();
    }
    if (!result || typeof result !== 'object' || Array.isArray(result)) throw psnTemporaryFailure();
    if (!res.ok) throw new ApiError(res.status, result as Record<string, unknown>);
    return result as T;
  }
  const contentType = res.headers.get('Content-Type')?.split(';', 1)[0].trim().toLowerCase() ?? '';
  const retryAfterHeader = res.status === 429 ? parseRetryAfterSeconds(res.headers.get('Retry-After')) : null;
  const text = await res.text();
  if (contentType === 'text/html' || contentType === 'application/xhtml+xml') {
    if (res.status === 413 || looksLikeGatewayPayloadTooLarge(text)) {
      throw payloadTooLarge(413, pathname);
    }
    if (res.status === 429) throw rateLimitedError(retryAfterHeader);
    throw serviceUnavailable(res.status);
  }
  const trimmed = text.trim();
  if (!trimmed) {
    if (!res.ok) {
      if (res.status === 413) throw payloadTooLarge(413, pathname);
      if (res.status === 429) throw rateLimitedError(retryAfterHeader);
      if (res.status >= 500) throw serviceUnavailable(res.status);
      throw new ApiError(res.status, {});
    }
    return {} as T;
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    if (res.status === 413 || looksLikeGatewayPayloadTooLarge(trimmed)) {
      throw payloadTooLarge(res.status === 200 ? 413 : res.status, pathname);
    }
    if (res.status === 429) throw rateLimitedError(retryAfterHeader);
    throw serviceUnavailable(res.status);
  }
  if (!res.ok) {
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      if (res.status === 413) throw payloadTooLarge(413, pathname);
      if (res.status === 429) throw rateLimitedError(retryAfterHeader);
      throw serviceUnavailable(res.status);
    }
    const rawBody = parsed as Record<string, unknown>;
    const body = res.status === 429
      ? {
        ...rawBody,
        code: rawBody.code || 'rate_limited',
        ...(retryAfterHeader != null && !(typeof rawBody.retry_after === 'number' && rawBody.retry_after > 0)
          ? { retry_after: retryAfterHeader }
          : {}),
      }
      : rawBody;
    const detail = typeof body.detail === 'string' ? body.detail.trim() : '';
    if (res.status === 413 && (!detail || looksLikeHtml(detail) || looksLikeGatewayPayloadTooLarge(detail) || looksLikeInternalGatewayError(detail))) {
      throw payloadTooLarge(413, pathname);
    }
    if (detail && looksLikeGatewayPayloadTooLarge(detail)) {
      throw payloadTooLarge(413, pathname);
    }
    if ((res.status >= 500 && !detail) || (detail && (looksLikeHtml(detail) || looksLikeInternalGatewayError(detail)))) {
      throw serviceUnavailable(res.status);
    }
    // Card 655: a conta precisa aceitar os termos vigentes; o AuthProvider leva à tela de aceite.
    if (body?.code === 'terms_required' && typeof window !== 'undefined') window.dispatchEvent(new Event('timedefora:terms-required'));
    throw new ApiError(res.status, body);
  }
  return parsed as T;
}

export const get = <T,>(p: string, init?: RequestInit) => api<T>(p, init);
export const post = <T,>(p: string, json?: unknown) => api<T>(p, { method: 'POST', json: json ?? {} });
export const put = <T,>(p: string, json?: unknown) => api<T>(p, { method: 'PUT', json: json ?? {} });
export const patch = <T,>(p: string, json?: unknown) => api<T>(p, { method: 'PATCH', json: json ?? {} });
export const del = <T,>(p: string, json?: unknown) => api<T>(p, { method: 'DELETE', json });

type InflightPrefetch = {
  controller: AbortController;
  promise: Promise<unknown>;
  startedAt: number;
};

// Card 564: pré-início de uso único (em voo, sem cache) apenas para a parte pública da home.
// Nunca guarda reserva, cotação de preço ou dado de usuário; ao ser consumido é apagado na hora.
const ALLOWED_PREFETCH_PATHS = new Set(['/catalog/home?part=public']);
const PREFETCH_MAX_AGE_MS = 10_000;
const inflightPrefetches = new Map<string, InflightPrefetch>();

export function prefetchOnce(path: string): void {
  if (typeof window === 'undefined' || !ALLOWED_PREFETCH_PATHS.has(path)) return;
  const existing = inflightPrefetches.get(path);
  if (existing && !existing.controller.signal.aborted && Date.now() - existing.startedAt < PREFETCH_MAX_AGE_MS) {
    return;
  }
  if (existing) existing.controller.abort();
  const controller = new AbortController();
  const promise = api(path, { signal: controller.signal });
  // Evita rejeição não tratada se a rota mudar ou entrar em manutenção antes do consumo.
  promise.catch(() => {});
  inflightPrefetches.set(path, { controller, promise, startedAt: Date.now() });
}

export function abortPrefetch(path: string): void {
  const entry = inflightPrefetches.get(path);
  if (!entry) return;
  inflightPrefetches.delete(path);
  entry.controller.abort();
}

export function consumePrefetch<T>(path: string, signal?: AbortSignal): Promise<T> | null {
  const entry = inflightPrefetches.get(path);
  if (!entry) return null;
  inflightPrefetches.delete(path);
  if (entry.controller.signal.aborted || Date.now() - entry.startedAt >= PREFETCH_MAX_AGE_MS) {
    entry.controller.abort();
    return null;
  }
  if (signal) {
    if (signal.aborted) {
      entry.controller.abort();
      return null;
    }
    signal.addEventListener('abort', () => entry.controller.abort(), { once: true });
  }
  return entry.promise as Promise<T>;
}
