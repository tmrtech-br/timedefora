'use client';
import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useEffect } from 'react';
import AuthCard from '@/components/AuthCard';
import MfaForm from '@/components/mfa/MfaForm';
import { canManageMfa, safeNextPath, useAuth } from '@/lib/auth';

function Mfa() {
  const router = useRouter();
  const { me, loading, logout } = useAuth();
  const destination = safeNextPath(useSearchParams().get('proximo'), me?.roles.includes('owner') ? '/proprietario' : '/admin');
  useEffect(() => {
    if (loading || canManageMfa(me)) return;
    router.replace(!me ? '/entrar' : me.email_verified ? '/' : '/verificar-email');
  }, [loading, me, router]);
  async function switchAccount() {
    await logout();
    router.push('/entrar');
  }
  if (loading || !canManageMfa(me)) return null;
  return (
    <AuthCard title="Verificação em duas etapas" subtitle="Use o autenticador da sua conta Time de Fora. O código da Sony é solicitado somente no site da PlayStation.">
      <MfaForm onDone={() => router.push(destination)} />
      <button type="button" className="link-btn" onClick={() => void switchAccount()}>Sair e entrar com outra conta</button>
    </AuthCard>
  );
}
export default function Page() { return <Suspense><Mfa /></Suspense>; }
