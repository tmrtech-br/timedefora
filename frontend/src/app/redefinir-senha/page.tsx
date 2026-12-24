'use client';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { Suspense, useId, useState } from 'react';
import AuthCard from '@/components/AuthCard';
import StatusPanel from '@/components/StatusPanel';
import { ApiError, post } from '@/lib/api';
import { PasswordConfirmation, PasswordField, PasswordRequirements, passwordMeetsRequirements } from '@/components/PasswordFields';
import { BusyButton } from '@/components/busy/Busy';

function Reset() {
  const token = useSearchParams().get('token') || '';
  const [pw, setPw] = useState('');
  const [pw2, setPw2] = useState('');
  const [done, setDone] = useState(false);
  const [error, setError] = useState('');
  const [expired, setExpired] = useState('');
  const [saving, setSaving] = useState(false);
  const requirementsId = useId();
  const confirmationId = useId();
  const mismatch = Boolean(pw2) && pw !== pw2;
  const canSubmit = passwordMeetsRequirements(pw) && pw === pw2 && !saving;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!canSubmit) return;
    setError('');
    setSaving(true);
    try {
      await post('/auth/password/reset', { token, password: pw, password_confirm: pw2 });
      setPw('');
      setPw2('');
      setDone(true);
    }
    catch (err) {
      if (err instanceof ApiError && err.code === 'invalid_token') setExpired(err.message);
      else setError(err instanceof ApiError ? err.message : 'Não foi possível salvar. Tente novamente.');
    }
    finally { setSaving(false); }
  }
  if (!token || expired) return (
    <AuthCard title="Link inválido">
      <StatusPanel kind="error" title={expired ? 'Este link não vale mais' : 'Este link está incompleto'}
        actions={<><Link className="btn primary" href="/recuperar-senha">Pedir novo link</Link><Link className="btn" href="/entrar">Voltar para entrar</Link></>}>
        <p>{expired || 'Abra o link exatamente como chegou no e-mail ou peça um novo.'}</p>
      </StatusPanel>
    </AuthCard>
  );
  if (done) return (
    <AuthCard title="Senha alterada">
      <StatusPanel kind="ok" title="Sua nova senha está valendo" actions={<a className="btn primary" href="/entrar">Entrar</a>}>
        <p>Todas as sessões foram encerradas. Entre novamente com a nova senha.</p>
      </StatusPanel>
    </AuthCard>
  );
  return (
    <AuthCard title="Criar nova senha">
      <form className="stack" onSubmit={submit}>
        <PasswordField label="Nova senha" value={pw} onChange={(value) => { setPw(value); setError(''); }} describedBy={requirementsId} />
        <PasswordRequirements password={pw} id={requirementsId} />
        <PasswordField label="Confirmar nova senha" value={pw2} onChange={(value) => { setPw2(value); setError(''); }}
          describedBy={confirmationId} invalid={mismatch} />
        <PasswordConfirmation id={confirmationId} value={pw2} mismatch={mismatch} />
        {error && <StatusPanel kind="error" title={error} />}
        <BusyButton type="submit" className="btn primary block" busy={saving} busyLabel="Salvando…" disabled={!canSubmit}>Salvar senha</BusyButton>
      </form>
    </AuthCard>
  );
}
export default function Page() { return <Suspense><Reset /></Suspense>; }
