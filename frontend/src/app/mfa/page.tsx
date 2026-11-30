'use client';
import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useEffect, useState } from 'react';
import AuthCard from '@/components/AuthCard';
import CodeField from '@/components/CodeField';
import QrCode from '@/components/QrCode';
import { ApiError, post } from '@/lib/api';
import { isStaff, useAuth } from '@/lib/auth';

function Mfa() {
  const router = useRouter();
  const next = useSearchParams().get('proximo') || '/admin';
  const { me, loading, refresh, logout } = useAuth();
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const [sending, setSending] = useState(false);
  const [enrollment, setEnrollment] = useState<{ secret: string; otpauth_uri: string }>();
  const [recovery, setRecovery] = useState<string[]>([]);
  const setupRequired = me?.roles.includes('superadmin') && !me.mfa_enabled;
  const destination = next.startsWith('/') && !next.startsWith('//') && !next.includes('\\') ? next : '/';
  useEffect(() => {
    if (loading || isStaff(me)) return;
    router.replace(!me ? '/entrar' : me.email_verified ? '/' : '/verificar-email');
  }, [loading, me, router]);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (sending) return;
    setError(''); setSending(true);
    try {
      if (setupRequired) {
        const result = await post<{ recovery_codes: string[] }>('/me/mfa/confirm', { code });
        setRecovery(result.recovery_codes);
        setEnrollment(undefined);
        setCode('');
        await refresh();
        setSending(false);
      } else {
        await post('/auth/mfa/verify', { code });
        await refresh();
        router.push(destination);
      }
    }
    catch (err) { setError(err instanceof ApiError ? err.message : 'Não foi possível confirmar. Tente novamente.'); setSending(false); }
  }
  async function startEnrollment() {
    setError('');
    setSending(true);
    try { setEnrollment(await post('/me/mfa/setup')); }
    catch (err) { setError(err instanceof ApiError ? err.message : 'Não foi possível iniciar a configuração.'); }
    finally { setSending(false); }
  }
  async function switchAccount() {
    await logout();
    router.push('/entrar');
  }
  if (loading || !isStaff(me)) return null;
  return (
    <AuthCard title="Verificação em duas etapas" subtitle="Digite o código do seu aplicativo autenticador (ou um código de recuperação).">
      {recovery.length > 0 ? <div className="stack">
        <p>Guarde os códigos de recuperação em local seguro.</p>
        <ul>{recovery.map((item) => <li key={item}><code>{item}</code></li>)}</ul>
        <button type="button" className="btn primary" onClick={() => router.push(destination)}>Continuar</button>
      </div> : setupRequired && !enrollment ? <>
        {error && <p role="alert">{error}</p>}
        <button type="button" className="btn primary" disabled={sending} onClick={() => void startEnrollment()}>Ativar autenticação em dois fatores</button>
      </> : <form className="stack" onSubmit={submit}>
        {enrollment && <div className="stack">
          <QrCode value={enrollment.otpauth_uri} label="QR code para configurar o aplicativo autenticador" />
          <p>Chave para configuração manual <code style={{ overflowWrap: 'anywhere' }}>{enrollment.secret}</code></p>
        </div>}
        <CodeField label="Código" maxLength={20} value={code} error={error} onError={setError}
          onChange={(value) => { setCode(value.trim()); setError(''); }} fromClipboard={(copied) => copied.slice(0, 20)} />
        <button className="btn primary block" disabled={code.length < 6 || sending}>{sending ? 'Confirmando…' : 'Confirmar'}</button>
      </form>}
      <button type="button" className="link-btn" onClick={() => void switchAccount()}>Sair e entrar com outra conta</button>
    </AuthCard>
  );
}
export default function Page() { return <Suspense><Mfa /></Suspense>; }
