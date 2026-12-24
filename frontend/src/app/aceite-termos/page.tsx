'use client';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useEffect, useState } from 'react';
import AuthCard from '@/components/AuthCard';
import { Alert } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import styles from '../cadastrar/register.module.css';
import settingsStyles from '../configuracoes/settings.module.css';
import { BusyButton } from '@/components/busy/Busy';

export default function AceiteTermosPage() {
  const router = useRouter();
  const { me, loading, refresh, logout } = useAuth();
  const [acceptTerms, setAcceptTerms] = useState(false);
  const [acceptPrivacy, setAcceptPrivacy] = useState(false);
  const [confirmAdult, setConfirmAdult] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (loading) return;
    if (!me) {
      router.replace('/entrar');
    } else if (!me.terms_pending) {
      router.replace('/');
    }
  }, [loading, me, router]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    setError('');
    if (!acceptTerms || !acceptPrivacy || !confirmAdult) {
      setError('Aceite os Termos de Uso, a Política de Privacidade e confirme ter 18 anos ou mais para continuar.');
      return;
    }
    setBusy(true);
    try {
      await post('/me/accept-terms', { accept_terms: acceptTerms, accept_privacy: acceptPrivacy, confirm_adult: confirmAdult });
      await refresh();
      router.push('/');
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Não foi possível registrar o aceite. Tente novamente.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthCard
      title="Aceite os termos para continuar"
      subtitle="Para concluir seu cadastro com Google, leia e aceite os documentos abaixo."
    >
      {error && <Alert kind="error">{error}</Alert>}
      <form className={`stack ${styles.form}`} onSubmit={submit} noValidate>
        <div className={styles.consents}>
          <label className={settingsStyles.switchRow}>
            <span>
              Declaro ter <b>18 anos ou mais</b> (a contratação é exclusiva para maiores de 18 anos).
            </span>
            <input
              className={`switch ${settingsStyles.toggle}`}
              type="checkbox"
              role="switch"
              checked={confirmAdult}
              onChange={(e) => setConfirmAdult(e.target.checked)}
            />
          </label>
          <label className={settingsStyles.switchRow}>
            <span>
              Li e aceito os{' '}
              <Link className="link-purple" href="/termos" target="_blank" rel="noopener noreferrer">
                termos de uso
              </Link>{' '}
              e a{' '}
              <Link className="link-purple" href="/politica-cancelamento" target="_blank" rel="noopener noreferrer">
                política de cancelamento e reembolso
              </Link>
              .
            </span>
            <input
              className={`switch ${settingsStyles.toggle}`}
              type="checkbox"
              role="switch"
              checked={acceptTerms}
              onChange={(e) => setAcceptTerms(e.target.checked)}
            />
          </label>
          <label className={settingsStyles.switchRow}>
            <span>
              Li e aceito a{' '}
              <Link className="link-purple" href="/privacidade" target="_blank" rel="noopener noreferrer">
                política de privacidade
              </Link>
              .
            </span>
            <input
              className={`switch ${settingsStyles.toggle}`}
              type="checkbox"
              role="switch"
              checked={acceptPrivacy}
              onChange={(e) => setAcceptPrivacy(e.target.checked)}
            />
          </label>
        </div>
        <BusyButton type="submit" className="btn primary block" busy={busy} busyLabel="Salvando…" disabled={busy || !acceptTerms || !acceptPrivacy || !confirmAdult}>
          Continuar
        </BusyButton>
      </form>
      <p className="small muted" style={{ textAlign: 'center' }}>
        <a
          className="link-purple"
          href="#sair"
          onClick={async (e) => {
            e.preventDefault();
            await logout();
            router.push('/entrar');
          }}
        >
          Sair da conta
        </a>
      </p>
    </AuthCard>
  );
}
