// Cliente HTTP: sempre via /api (mesma origem), envia cookie de sessão e o header CSRF (double-submit).
export class ApiError extends Error {
  status: number;
  code: string;
  fields: Record<string, string>;
  data: Record<string, unknown>;
  constructor(status: number, body: Record<string, unknown>) {
    super(typeof body.detail === 'string' ? body.detail : 'Não foi possível concluir a operação.');
    this.status = status;
    this.code = String(body.code || 'error');
    this.fields = (body.fields as Record<string, string>) || {};
    this.data = body;
  }
}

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
  const text = await res.text();
  let data: Record<string, unknown> = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { detail: text };
  }
  if (!res.ok) throw new ApiError(res.status, data);
  return data as T;
}

export const get = <T,>(p: string, init?: RequestInit) => api<T>(p, init);
export const post = <T,>(p: string, json?: unknown) => api<T>(p, { method: 'POST', json: json ?? {} });
export const put = <T,>(p: string, json?: unknown) => api<T>(p, { method: 'PUT', json: json ?? {} });
export const patch = <T,>(p: string, json?: unknown) => api<T>(p, { method: 'PATCH', json: json ?? {} });
export const del = <T,>(p: string, json?: unknown) => api<T>(p, { method: 'DELETE', json });
