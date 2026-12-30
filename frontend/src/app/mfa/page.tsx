'use client';
import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useEffect, useState } from 'react';
import AuthCard from '@/components/AuthCard';
import MfaForm from '@/components/mfa/MfaForm';
import { get } from '@/lib/api';
import { canManageMfa, isStaff, safeNextPath, useAuth } from '@/lib/auth';

function Mfa() {
  const router = useRouter();
  const { me, loading, logout } = useAuth();
  const isOwnerOrStaff = isStaff(me) || !!me?.roles.includes('owner');
  const needsStreamerProbe = Boolean(!loading && me && !isOwnerOrStaff && me.email_verified && typeof me.is_streamer !== 'boolean');
  const probeUserId = needsStreamerProbe ? (me?.id ?? 'current') : '';
  const [streamerProbe, setStreamerProbe] = useState<'idle' | 'loading' | 'linked' | 'none'>('idle');
  useEffect(() => {
    if (!probeUserId) {
      setStreamerProbe('idle');
      return;
    }
    let active = true;
    setStreamerProbe('loading');
    void get<{ linked?: boolean; status?: string }>('/streamer/access').then(
      (res) => {
        if (active) setStreamerProbe(res?.linked === true && res.status !== 'archived' ? 'linked' : 'none');
      },
      () => {
        if (active) setStreamerProbe('none');
      },
    );
    return () => { active = false; };
  }, [probeUserId]);

  const linkedStreamer = streamerProbe === 'linked';
  // Se MFA já está ativo, não segura a tela aguardando /streamer/access: já pode confirmar o código (M2/B5).
  const probing = needsStreamerProbe && !me?.mfa_enabled && (streamerProbe === 'idle' || streamerProbe === 'loading');
  const eligible = canManageMfa(me, linkedStreamer);
  const fallback = me?.roles.includes('owner') ? '/proprietario' : (me?.is_streamer || linkedStreamer) ? '/streamer' : '/admin';
  const destination = safeNextPath(useSearchParams().get('proximo'), fallback);
  const isStreamerOnly = Boolean((me?.is_streamer || linkedStreamer) && !me?.roles.includes('owner'));

  useEffect(() => {
    if (loading || probing || eligible) return;
    router.replace(!me ? '/entrar' : me.email_verified ? '/' : '/verificar-email');
  }, [loading, probing, eligible, me, router]);
  async function switchAccount() {
    await logout();
    router.push('/entrar');
  }
  if (loading || probing || !eligible) return null;
  const subtitle = isStreamerOnly
    ? 'Use o autenticador da sua conta Time de Fora para proteger sua conta e autorizar alterações na chave Pix.'
    : 'Use o autenticador da sua conta Time de Fora. O código da Sony é solicitado somente no site da PlayStation.';
  return (
    <AuthCard title="Verificação em duas etapas" subtitle={subtitle}>
      <MfaForm linkedStreamer={linkedStreamer} onDone={() => router.push(destination)} />
      <button type="button" className="link-btn" onClick={() => void switchAccount()}>Sair e entrar com outra conta</button>
    </AuthCard>
  );
}
export default function Page() { return <Suspense><Mfa /></Suspense>; }
