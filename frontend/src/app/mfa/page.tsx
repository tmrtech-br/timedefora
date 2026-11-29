'use client';
import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useEffect, useState } from 'react';
import AuthCard from '@/components/AuthCard';
import CodeField from '@/components/CodeField';
import { ApiError, post } from '@/lib/api';
import { isStaff, useAuth } from '@/lib/auth';

function Mfa() {
  const router = useRouter();
  const next = useSearchParams().get('proximo') || '/admin';
  const { me, loading, refresh, logout } = useAuth();
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const [sending, setSending] = useState(false);
  useEffect(() => {
    if (loading || isStaff(me)) return;
    router.replace(!me ? '/entrar' : me.email_verified ? '/' : '/verificar-email');
  }, [loading, me, router]);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (sending) return;
    setError(''); setSending(true);
    try { await post('/auth/mfa/verify', { code }); await refresh(); router.push(next.startsWith('/') && !next.startsWith('//') && !next.includes('\\') ? next : '/'); }
    catch (err) { setError(err instanceof ApiError ? err.message : 'Não foi possível confirmar. Tente novamente.'); setSending(false); }
  }
  async function switchAccount() {
    await logout();
    router.push('/entrar');
  }
  if (loading || !isStaff(me)) return null;
  return (
    <AuthCard title="Verificação em duas etapas" subtitle="Digite o código do seu aplicativo autenticador (ou um código de recuperação).">
      <form className="stack" onSubmit={submit}>
        <CodeField label="Código" maxLength={20} value={code} error={error} onError={setError}
          onChange={(value) => { setCode(value.trim()); setError(''); }} fromClipboard={(copied) => copied.slice(0, 20)} />
        <button className="btn primary block" disabled={code.length < 6 || sending}>{sending ? 'Confirmando…' : 'Confirmar'}</button>
      </form>
      <button type="button" className="link-btn" onClick={() => void switchAccount()}>Sair e entrar com outra conta</button>
    </AuthCard>
  );
}
export default function Page() { return <Suspense><Mfa /></Suspense>; }
