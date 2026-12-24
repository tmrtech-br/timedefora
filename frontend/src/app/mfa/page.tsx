'use client';
import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useEffect, useState } from 'react';
import AuthCard from '@/components/AuthCard';
import CodeField from '@/components/CodeField';
import DigitCodeField from '@/components/DigitCodeField';
import QrCode from '@/components/QrCode';
import { ApiError, post } from '@/lib/api';
import { canManageMfa, safeNextPath, useAuth } from '@/lib/auth';
import { BusyButton } from '@/components/busy/Busy';

function Mfa() {
  const router = useRouter();
  const { me, loading, refresh, logout } = useAuth();
  const [code, setCode] = useState('');
  const [useRecovery, setUseRecovery] = useState(false);
  const [error, setError] = useState('');
  const [sending, setSending] = useState(false);
  const [enrollment, setEnrollment] = useState<{ secret: string; otpauth_uri: string }>();
  const [recovery, setRecovery] = useState<string[]>([]);
  const setupRequired = canManageMfa(me) && !me?.mfa_enabled;
  const destination = safeNextPath(useSearchParams().get('proximo'), me?.roles.includes('owner') ? '/proprietario' : '/admin');
  useEffect(() => {
    if (loading || canManageMfa(me)) return;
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
  if (loading || !canManageMfa(me)) return null;
  return (
    <AuthCard title="Verificação em duas etapas" subtitle="Use o autenticador da sua conta Time de Fora. O código da Sony é solicitado somente no site da PlayStation.">
      {recovery.length > 0 ? <div className="stack">
        <p>Guarde os códigos de recuperação em local seguro.</p>
        <ul>{recovery.map((item) => <li key={item}><code>{item}</code></li>)}</ul>
        <button type="button" className="btn primary" onClick={() => router.push(destination)}>Continuar</button>
      </div> : setupRequired && !enrollment ? <>
        {error && <p role="alert">{error}</p>}
        <BusyButton className="btn primary" busy={sending} busyLabel="Preparando…" disabled={sending} onClick={() => void startEnrollment()}>Ativar autenticação em dois fatores</BusyButton>
      </> : <form className="stack" onSubmit={submit}>
        {enrollment && <div className="stack">
          <div style={{ display: 'flex', justifyContent: 'center' }}><QrCode value={enrollment.otpauth_uri} label="QR code para configurar o aplicativo autenticador" /></div>
          <p>Chave para configuração manual <code style={{ overflowWrap: 'anywhere' }}>{enrollment.secret}</code></p>
        </div>}
        {setupRequired || !useRecovery ? (
          <DigitCodeField
            label="Código de 6 dígitos"
            length={6}
            autoComplete="one-time-code"
            value={code}
            error={error}
            onError={setError}
            onChange={(value) => { setCode(value); setError(''); }}
          />
        ) : (
          <CodeField label="Código de recuperação" maxLength={20} value={code} error={error} onError={setError}
            onChange={(value) => { setCode(value.trim()); setError(''); }} fromClipboard={(copied) => copied.slice(0, 20)} />
        )}
        <BusyButton type="submit" className="btn primary block" busy={sending} busyLabel="Confirmando…" disabled={(setupRequired || !useRecovery ? code.length !== 6 : code.length < 6) || sending}>Confirmar</BusyButton>
        {!setupRequired && (
          <button
            type="button"
            className="link-btn"
            onClick={() => { setUseRecovery((v) => !v); setCode(''); setError(''); }}
          >
            {useRecovery ? 'Voltar ao código de 6 dígitos' : 'Usar código de recuperação'}
          </button>
        )}
      </form>}
      <button type="button" className="link-btn" onClick={() => void switchAccount()}>Sair e entrar com outra conta</button>
    </AuthCard>
  );
}
export default function Page() { return <Suspense><Mfa /></Suspense>; }
