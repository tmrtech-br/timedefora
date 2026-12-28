'use client';
import { usePathname, useRouter } from 'next/navigation';
import { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { ApiError, get, post } from './api';
import type { Me } from './types';

const TERMS_EXEMPT_PREFIXES = ['/aceite-termos', '/termos', '/privacidade', '/politica-cancelamento'];

function isTermsExempt(pathname: string | null): boolean {
  if (!pathname) return true;
  return TERMS_EXEMPT_PREFIXES.some((prefix) => pathname === prefix || pathname.startsWith(prefix + '/'));
}

type Ctx = { me: Me | null; loading: boolean; refresh: () => Promise<void>; logout: () => Promise<void> };
const AuthCtx = createContext<Ctx>({ me: null, loading: true, refresh: async () => {}, logout: async () => {} });

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);
  const refresh = useCallback(async () => {
    try {
      const s = await get<{ authenticated: boolean; user?: Me }>('/me/session');
      if (s.authenticated && s.user) {
        setMe(s.user);
      } else {
        setMe(null);
        if (typeof window !== 'undefined') window.dispatchEvent(new Event('timedefora:auth-logout'));
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        setMe(null);
        if (typeof window !== 'undefined') window.dispatchEvent(new Event('timedefora:auth-logout'));
      }
    } finally {
      setLoading(false);
    }
  }, []);
  const logout = useCallback(async () => {
    try { await post('/auth/logout'); } catch { /* sessão já encerrada */ }
    setMe(null);
    if (typeof window !== 'undefined') window.dispatchEvent(new Event('timedefora:auth-logout'));
  }, []);
  useEffect(() => { refresh(); }, [refresh]);
  useEffect(() => {
    if (!loading && me?.terms_pending && !isTermsExempt(pathname)) {
      router.replace('/aceite-termos');
    }
  }, [loading, me?.terms_pending, pathname, router]);
  return <AuthCtx.Provider value={{ me, loading, refresh, logout }}>{children}</AuthCtx.Provider>;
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
