'use client';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useState } from 'react';
import AuthCard from '@/components/AuthCard';
import GoogleButton from '@/components/GoogleButton';
import { PasswordField, passwordExceedsLimit } from '@/components/PasswordFields';
import { Alert, Field } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { safeNextPath, shouldPromptMfaAfterLogin, useAuth } from '@/lib/auth';
import { BusyButton } from '@/components/busy/Busy';

const GOOGLE_ERR: Record<string, string> = {
  cadastro_desativado: 'Novos cadastros estão desativados no momento.',
  google_vincular: 'Já existe uma conta com este e-mail. Entre com sua senha e vincule o Google em Perfil > Contas vinculadas.',
  google_conta_excluida: 'Este Google está ligado a uma conta excluída. Fale com o suporte.',
  email_unavailable: 'Este e-mail não pode ser usado em um novo cadastro. Fale com o suporte.',
  google_cancelado: 'Login com Google cancelado.', conta_suspensa: 'Conta suspensa. Fale com o suporte.',
  google_not_configured: 'Login com Google não configurado.', invalid_state: 'Sessão de login expirada. Tente novamente.',
};

function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const destination = safeNextPath(params.get('proximo'));
  const { refreshUser } = useAuth();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState(params.get('erro') ? GOOGLE_ERR[params.get('erro')!] || 'Não foi possível entrar com Google.' : '');
  const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (passwordExceedsLimit(password)) return;
    setBusy(true); setError('');
    try {
      const r = await post<{ mfa_required: boolean; email_verified: boolean }>('/auth/login', { email, password });
      const sessionUser = await refreshUser();
      if (shouldPromptMfaAfterLogin(r.mfa_required, sessionUser)) router.push(`/mfa?proximo=${encodeURIComponent(destination)}`);
      else if (!r.email_verified) router.push(destination === '/' ? '/verificar-email' : `/verificar-email?proximo=${encodeURIComponent(destination)}`);
      else router.push(destination);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Erro ao entrar.');
    } finally { setBusy(false); }
  }
  return (
    <AuthCard title={<>Entrar no timede<span style={{ color: "var(--purple)" }}>fora</span></>} subtitle="Acesse sua conta para reservar e jogar.">
      {error && <Alert kind="error">{error}</Alert>}
      <form className="stack" onSubmit={submit} noValidate>
        <Field label="E-mail" required><input maxLength={254} type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} /></Field>
        <PasswordField label="Senha" value={password} onChange={setPassword} autoComplete="current-password" />
        <BusyButton type="submit" className="btn primary block" busy={busy} busyLabel="Entrando…" disabled={busy || !email || !password || passwordExceedsLimit(password)}>Entrar</BusyButton>
      </form>
      <GoogleButton />
      <div className="spread small">
        <Link className="link-purple" href="/recuperar-senha">Esqueci minha senha</Link>
        <Link className="link-purple" href={destination === '/' ? '/cadastrar' : `/cadastrar?proximo=${encodeURIComponent(destination)}`}>Criar conta</Link>
      </div>
    </AuthCard>
  );
}

export default function Page() { return <Suspense><LoginForm /></Suspense>; }
