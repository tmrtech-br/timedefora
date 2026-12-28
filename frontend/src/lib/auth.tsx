'use client';
import { usePathname, useRouter } from 'next/navigation';
import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { ApiError, get, post, safeErrorMessage } from './api';
import type { Me } from './types';

const TERMS_EXEMPT_PREFIXES = ['/aceite-termos', '/termos', '/privacidade', '/politica-cancelamento'];

function isTermsExempt(pathname: string | null): boolean {
  if (!pathname) return true;
  return TERMS_EXEMPT_PREFIXES.some((prefix) => pathname === prefix || pathname.startsWith(prefix + '/'));
}

const SESSION_TIMEOUT_MS = 15_000;

export type SessionStatus = 'loading' | 'authenticated' | 'unauthenticated' | 'error';

export type SessionCheckResult =
  | { status: 'authenticated'; user: Me; error: null }
  | { status: 'unauthenticated'; user: null; error: null }
  | { status: 'error'; user: null; error: ApiError };

export function classifySessionResponse(s: { authenticated: boolean; user?: Me }): SessionCheckResult {
  if (s.authenticated && s.user) {
    return { status: 'authenticated', user: s.user, error: null };
  }
  if (!s.authenticated) {
    return { status: 'unauthenticated', user: null, error: null };
  }
  return {
    status: 'error',
    user: null,
    error: new ApiError(503, { code: 'session_unavailable', detail: 'Não foi possível verificar sua sessão. Tente novamente.' }),
  };
}

export function classifySessionError(e: unknown): SessionCheckResult {
  if (e instanceof ApiError && e.status === 401) {
    return { status: 'unauthenticated', user: null, error: null };
  }
  const error = e instanceof ApiError
    ? e
    : new ApiError(0, { code: 'network', detail: safeErrorMessage(e, 'Não foi possível verificar sua sessão. Tente novamente.') });
  return { status: 'error', user: null, error };
}

type Ctx = {
  me: Me | null;
  loading: boolean;
  sessionStatus: SessionStatus;
  sessionError: ApiError | null;
  refresh: () => Promise<void>;
  logout: () => Promise<void>;
};
const AuthCtx = createContext<Ctx>({
  me: null,
  loading: true,
  sessionStatus: 'loading',
  sessionError: null,
  refresh: async () => {},
  logout: async () => {},
});

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);
  const [sessionStatus, setSessionStatus] = useState<SessionStatus>('loading');
  const [sessionError, setSessionError] = useState<ApiError | null>(null);
  const hasUserRef = useRef(false);
  const requestIdRef = useRef(0);
  const refresh = useCallback(async () => {
    const reqId = ++requestIdRef.current;
    // Sem resposta, vira erro de sessão (com "Tentar novamente") em vez de carregar para sempre.
    // AbortController em vez de AbortSignal.timeout: navegadores antigos não têm o segundo.
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), SESSION_TIMEOUT_MS);
    try {
      const s = await get<{ authenticated: boolean; user?: Me }>('/me/session', { signal: controller.signal });
      if (requestIdRef.current !== reqId) return;
      const result = classifySessionResponse(s);
      if (result.status === 'authenticated') {
        hasUserRef.current = true;
        setMe(result.user);
        setSessionStatus('authenticated');
        setSessionError(null);
      } else if (result.status === 'unauthenticated') {
        hasUserRef.current = false;
        setMe(null);
        setSessionStatus('unauthenticated');
        setSessionError(null);
        if (typeof window !== 'undefined') window.dispatchEvent(new Event('timedefora:auth-logout'));
      } else if (!hasUserRef.current) {
        setSessionStatus('error');
        setSessionError(result.error);
      }
    } catch (e) {
      if (requestIdRef.current !== reqId) return;
      const result = classifySessionError(e);
      if (result.status === 'unauthenticated') {
        hasUserRef.current = false;
        setMe(null);
        setSessionStatus('unauthenticated');
        setSessionError(null);
        if (typeof window !== 'undefined') window.dispatchEvent(new Event('timedefora:auth-logout'));
      } else if (!hasUserRef.current) {
        setSessionStatus('error');
        setSessionError(result.error);
      }
    } finally {
      clearTimeout(timer);
      if (requestIdRef.current === reqId) setLoading(false);
    }
  }, []);
  const logout = useCallback(async () => {
    requestIdRef.current += 1;
    try { await post('/auth/logout'); } catch { /* sessão já encerrada */ }
    hasUserRef.current = false;
    setMe(null);
    setSessionStatus('unauthenticated');
    setSessionError(null);
    // A checagem em voo foi descartada acima e não desliga mais o carregamento.
    setLoading(false);
    if (typeof window !== 'undefined') window.dispatchEvent(new Event('timedefora:auth-logout'));
  }, []);
  useEffect(() => { refresh(); }, [refresh]);
  useEffect(() => {
    if (!loading && me?.terms_pending && !isTermsExempt(pathname)) {
      router.replace('/aceite-termos');
    }
  }, [loading, me?.terms_pending, pathname, router]);
  return (
    <AuthCtx.Provider value={{ me, loading, sessionStatus, sessionError, refresh, logout }}>
      {children}
    </AuthCtx.Provider>
  );
}

export const useAuth = () => useContext(AuthCtx);
export const isStaff = (me: Me | null) => !!me && me.roles.some((r) => ['operator', 'admin', 'superadmin'].includes(r));

/** Garante redirecionamento apenas para rota interna da aplicação (bloqueia //, barra invertida e caracteres de controle). */
export function safeNextPath(next: string | null | undefined, fallback = '/'): string {
  const target = next || fallback;
  return target.startsWith('/') && !target.startsWith('//') && !target.includes('\\') && !/[\u0000-\u001f]/.test(target) ? target : '/';
}

/** Papéis que podem configurar e confirmar o TOTP da própria conta. */
export const canManageMfa = (me: Me | null) => isStaff(me) || !!me?.roles.includes('owner');
