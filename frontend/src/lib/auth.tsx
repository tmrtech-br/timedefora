'use client';
import { usePathname, useRouter } from 'next/navigation';
import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { ApiError, get, post } from './api';
import type { Me } from './types';

// Card 655: sem o aceite, só ficam abertos o próprio aceite, os documentos, o suporte, a entrada na conta e a
// tela de jogo (a sessão em andamento nunca é derrubada; quem recusa começar uma nova é o servidor).
const TERMS_FREE_PREFIXES = [
  '/aceite-termos', '/termos', '/privacidade', '/politica-cancelamento', '/historico-termos',
  '/jogar', '/suporte', '/conta-excluida',
  '/entrar', '/mfa', '/verificar-email', '/recuperar-senha', '/redefinir-senha',
];

type TermsAccount = Pick<Me, 'terms_pending' | 'active_session' | 'roles' | 'has_password'>;

/** Conta restrita por falta de aceite. A equipe é cobrada só ao reservar; sessão em andamento segue até o fim. */
export function isRestricted(me: TermsAccount | null | undefined): boolean {
  if (!me?.terms_pending || me.active_session) return false;
  return !me.roles?.some((r) => ['operator', 'admin', 'superadmin'].includes(r));
}

export function shouldRedirectToTerms(pathname: string | null | undefined, me: TermsAccount | null | undefined): boolean {
  if (!pathname || !isRestricted(me)) return false;
  // Conta só Google precisa definir uma senha no perfil antes de excluir a conta.
  if (me?.has_password === false && pathname === '/perfil') return false;
  return !TERMS_FREE_PREFIXES.some((prefix) => pathname === prefix || pathname.startsWith(prefix + '/'));
}

// Passado esse tempo sem resposta, quem ainda não é conhecido vira "erro de sessão". A requisição não é
// abortada: a resposta tardia vale, e `loading` continua para nenhuma tela redirecionar antes dela.
export const SESSION_TIMEOUT_MS = 15_000;
const SESSION_ERROR_MESSAGE = 'Não foi possível verificar sua sessão. Tente novamente.';

export type SessionStatus = 'loading' | 'authenticated' | 'unauthenticated' | 'error';

export type SessionCheckResult =
  | { status: 'authenticated'; user: Me; error: null }
  | { status: 'unauthenticated'; user: null; error: null }
  | { status: 'error'; user: null; error: ApiError };

export function classifySessionResponse(s: { authenticated: boolean; user?: Me }): SessionCheckResult {
  if (s.authenticated === true && s.user) {
    return { status: 'authenticated', user: s.user, error: null };
  }
  // Só `false` explícito desloga: resposta vazia ou incompleta é erro.
  if (s.authenticated === false) {
    return { status: 'unauthenticated', user: null, error: null };
  }
  return {
    status: 'error',
    user: null,
    error: new ApiError(503, { code: 'session_unavailable', detail: SESSION_ERROR_MESSAGE }),
  };
}

export function classifySessionError(e: unknown): SessionCheckResult {
  if (e instanceof ApiError && e.status === 401) {
    return { status: 'unauthenticated', user: null, error: null };
  }
  const error = e instanceof ApiError
    ? e
    : new ApiError(0, { code: 'network', detail: SESSION_ERROR_MESSAGE }); // texto do navegador vem em inglês
  return { status: 'error', user: null, error };
}

type Ctx = {
  me: Me | null;
  loading: boolean;
  sessionStatus: SessionStatus;
  sessionError: ApiError | null;
  refresh: () => Promise<void>;
  refreshUser: () => Promise<Me | null>;
  logout: () => Promise<void>;
};
const AuthCtx = createContext<Ctx>({
  me: null,
  loading: true,
  sessionStatus: 'loading',
  sessionError: null,
  refresh: async () => {},
  refreshUser: async () => null,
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
  const latestRef = useRef<{ id: number; done: boolean; promise: Promise<Me | null> }>({ id: 0, done: true, promise: Promise.resolve(null) });
  const check = useCallback(async (reqId: number): Promise<Me | null> => {
    const timer = setTimeout(() => {
      if (requestIdRef.current !== reqId || hasUserRef.current) return;
      setSessionStatus('error');
      setSessionError(new ApiError(0, { code: 'timeout', detail: SESSION_ERROR_MESSAGE }));
    }, SESSION_TIMEOUT_MS);
    try {
      const s = await get<{ authenticated: boolean; user?: Me }>('/me/session');
      if (requestIdRef.current !== reqId) return null;
      const result = classifySessionResponse(s);
      if (result.status === 'authenticated') {
        hasUserRef.current = true;
        setMe(result.user);
        setSessionStatus('authenticated');
        setSessionError(null);
        return result.user;
      } else if (result.status === 'unauthenticated') {
        hasUserRef.current = false;
        setMe(null);
        setSessionStatus('unauthenticated');
        setSessionError(null);
        if (typeof window !== 'undefined') window.dispatchEvent(new Event('timedefora:auth-logout'));
        return null;
      } else if (!hasUserRef.current) {
        setSessionStatus('error');
        setSessionError(result.error);
      }
      return null;
    } catch (e) {
      if (requestIdRef.current !== reqId) return null;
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
      return null;
    } finally {
      clearTimeout(timer);
      if (requestIdRef.current === reqId) setLoading(false);
    }
  }, []);
  const refreshUser = useCallback((): Promise<Me | null> => {
    const reqId = ++requestIdRef.current;
    const latest: { id: number; done: boolean; promise: Promise<Me | null> } = { id: reqId, done: false, promise: Promise.resolve(null) };
    latestRef.current = latest;
    // Se outra checagem começou no meio, quem esperava esta só segue quando o estado da nova for aplicado.
    latest.promise = check(reqId).then((user) => {
      latest.done = true;
      return latestRef.current.id > reqId ? latestRef.current.promise : user;
    });
    return latest.promise;
  }, [check]);
  const refresh = useCallback((): Promise<void> => refreshUser().then(() => undefined), [refreshUser]);
  const logout = useCallback(async () => {
    requestIdRef.current += 1;
    try { await post('/auth/logout'); } catch { /* sessão já encerrada */ }
    // De novo: uma checagem iniciada durante o POST também não pode restaurar o usuário.
    requestIdRef.current += 1;
    hasUserRef.current = false;
    setMe(null);
    setSessionStatus('unauthenticated');
    setSessionError(null);
    // A checagem em voo foi descartada acima e não desliga mais o carregamento.
    setLoading(false);
    if (typeof window !== 'undefined') window.dispatchEvent(new Event('timedefora:auth-logout'));
  }, []);
  useEffect(() => { refresh(); }, [refresh]);
  // Depois de um erro, tenta de novo só quando a conexão volta ou a aba reaparece (sem temporizador, sem laço).
  useEffect(() => {
    if (sessionStatus !== 'error') return;
    const recheck = () => {
      if (document.visibilityState === 'visible' && latestRef.current.done) void refresh();
    };
    window.addEventListener('online', recheck);
    document.addEventListener('visibilitychange', recheck);
    return () => {
      window.removeEventListener('online', recheck);
      document.removeEventListener('visibilitychange', recheck);
    };
  }, [sessionStatus, refresh]);
  useEffect(() => {
    // A leitura guardada de "em sessão" pode estar velha (a sessão já acabou): quem decide é a reconsulta.
    if (loading || !me?.terms_pending || !shouldRedirectToTerms(pathname, { ...me, active_session: false })) return;
    let cancelled = false;
    get<{ authenticated: boolean; user?: Me }>('/me/session').then((s) => {
      if (cancelled || !shouldRedirectToTerms(pathname, s.user)) return;
      // O fragmento fica fora de `proximo`: assim o que vem depois do # nunca vai para o servidor.
      const { search, hash } = window.location;
      router.replace(`/aceite-termos?proximo=${encodeURIComponent(pathname + search)}${hash}`);
    }).catch(() => { /* sem resposta, fica onde está; o backend segue recusando */ });
    return () => { cancelled = true; };
  }, [loading, me, pathname, router]);
  // O servidor recusou uma ação por falta de aceite (os termos mudaram com a tela aberta).
  useEffect(() => {
    const onRequired = () => {
      void refreshUser().then((user) => {
        if (user?.terms_pending) router.push(`/aceite-termos?proximo=${encodeURIComponent(window.location.pathname + window.location.search)}`);
      });
    };
    window.addEventListener('timedefora:terms-required', onRequired);
    return () => window.removeEventListener('timedefora:terms-required', onRequired);
  }, [refreshUser, router]);
  return (
    <AuthCtx.Provider value={{ me, loading, sessionStatus, sessionError, refresh, refreshUser, logout }}>
      {children}
    </AuthCtx.Provider>
  );
}

export const useAuth = () => useContext(AuthCtx);
export const isStaff = (me: Me | null) => !!me && me.roles.some((r) => ['operator', 'admin', 'superadmin'].includes(r));

/** Origem fictícia, usada só para normalizar caminhos relativos. */
const INTERNAL_ORIGIN = 'https://interno.invalid';

/** Garante redirecionamento apenas para rota interna da aplicação, conferindo o caminho já normalizado. */
export function safeNextPath(next: string | null | undefined, fallback = '/'): string {
  const target = next || fallback;
  if (!target.startsWith('/') || target.startsWith('//') || target.includes('\\') || /[\u0000-\u001f\u007f-\u009f]/.test(target)) return '/';
  try {
    const { origin, pathname } = new URL(target, INTERNAL_ORIGIN);
    return origin === INTERNAL_ORIGIN && !pathname.startsWith('//') && !/^\/(%2f|%5c)/i.test(pathname) ? target : '/';
  } catch {
    return '/';
  }
}

/** B5 (PR #882): streamer com MFA ativo deve confirmar o 2º fator após login mesmo se /auth/login devolver mfa_required=false. */
export function shouldPromptMfaAfterLogin(
  mfaRequired: boolean,
  user: Pick<Me, 'mfa_enabled' | 'mfa_verified'> | null | undefined,
): boolean {
  return Boolean(mfaRequired || (user?.mfa_enabled && !user?.mfa_verified));
}

/** Papéis, vínculo de streamer ou conta com MFA já ativo (M2) que podem configurar, confirmar ou gerenciar o TOTP da própria conta. */
export const canManageMfa = (me: Me | null, linkedStreamer = false) =>
  Boolean(me) && (isStaff(me) || !!me?.roles.includes('owner') || me?.is_streamer === true || linkedStreamer || Boolean(me?.mfa_enabled));
