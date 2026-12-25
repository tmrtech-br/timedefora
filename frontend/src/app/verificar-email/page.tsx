'use client';
import { useRouter } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';
import AuthCard from '@/components/AuthCard';
import DigitCodeField from '@/components/DigitCodeField';
import StatusPanel from '@/components/StatusPanel';
import { Alert } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { safeNextPath, useAuth } from '@/lib/auth';
import { BusyButton } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';

export default function Verificar() {
  const router = useRouter();
  const { me, loading, refresh, logout } = useAuth();
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const [sent, setSent] = useState('');
  const [sending, setSending] = useState(false);
  const { isActing, act } = useActing();
  const leaving = useRef(false);
  const [cooldown, setCooldown] = useState(0);
  const [destination, setDestination] = useState('/jogos');
  useEffect(() => {
    const target = new URLSearchParams(window.location.search).get('proximo');
    if (target) setDestination(safeNextPath(target));
  }, []);
  useEffect(() => { if (!loading && !me && !leaving.current) router.replace('/entrar?proximo=/verificar-email'); }, [loading, me, router]);
  useEffect(() => { if (cooldown <= 0) return; const t = setTimeout(() => setCooldown(cooldown - 1), 1000); return () => clearTimeout(t); }, [cooldown]);
  if (me?.email_verified) return (
    <AuthCard title="E-mail confirmado">
      <StatusPanel kind="ok" title="Tudo certo com a sua conta" actions={<a className="btn primary" href={destination}>{destination === '/jogos' ? 'Ir para o catálogo' : 'Voltar ao jogo'}</a>}>
        <p>Agora você pode reservar e jogar.</p>
      </StatusPanel>
    </AuthCard>
  );
  async function verify(e: React.FormEvent) {
    e.preventDefault();
    if (sending) return;
    setError(''); setSent(''); setSending(true);
    try {
      await post('/auth/verify-email', { code });
      await refresh();
      setTimeout(() => router.push(destination), 1200);
    } catch (err) { setError(err instanceof ApiError ? err.message : 'Não foi possível confirmar. Tente novamente.'); }
    finally { setSending(false); }
  }
  const resend = () => act('resend', async () => {
    setError(''); setSent('');
    try { await post('/auth/resend-code'); setSent('Novo código enviado.'); setCode(''); setCooldown(60); }
    catch (err) { const e = err as ApiError; setError(e.message); if (e.data?.retry_after) setCooldown(Number(e.data.retry_after)); }
  });
  async function switchAccount() {
    leaving.current = true;
    await logout();
    router.push('/entrar');
  }
  return (
    <AuthCard title="Confirme seu e-mail" subtitle={me ? `Enviamos um código de 6 dígitos para ${me.email}. Ele expira em 10 minutos.` : ''}>
      {sent && <Alert kind="ok">{sent}</Alert>}
      <form className="stack" onSubmit={verify}>
        <DigitCodeField
          label="Código de verificação"
          length={6}
          autoComplete="one-time-code"
          value={code}
          error={error}
          onError={setError}
          onChange={(value) => { setCode(value); setError(''); }}
        />
        <BusyButton type="submit" className="btn primary block" busy={sending} busyLabel="Confirmando…" disabled={code.length !== 6 || sending}>Confirmar</BusyButton>
      </form>
      <BusyButton className="btn block" busy={isActing('resend')} busyLabel="Enviando…" onClick={() => void resend()} disabled={cooldown > 0}>{cooldown > 0 ? `Reenviar em ${cooldown}s` : 'Reenviar código'}</BusyButton>
      <p className="small muted">Não chegou? Olhe a caixa de spam antes de pedir outro código. Recursos pagos ficam bloqueados até a confirmação.</p>
      <button type="button" className="link-btn" onClick={() => void switchAccount()}>Usar outra conta</button>
    </AuthCard>
  );
}
