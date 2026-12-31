'use client';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useEffect, useState } from 'react';
import AuthCard from '@/components/AuthCard';
import { Alert, BlockError } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { safeNextPath, useAuth } from '@/lib/auth';
import { useApi } from '@/lib/hooks';
import AccountDeletion from '@/components/AccountDeletion';
import styles from '../cadastrar/register.module.css';
import settingsStyles from '../configuracoes/settings.module.css';
import { BusyButton } from '@/components/busy/Busy';

// Lido no navegador: volta para a página que pediu o aceite (ex.: a reserva).
const destination = () => {
  const next = new URLSearchParams(window.location.search).get('proximo');
  return safeNextPath(next && next + window.location.hash);
};

type Shown = { text_hash: string };

export default function AceiteTermosPage() {
  const router = useRouter();
  const { me, loading, refresh, logout } = useAuth();
  const [acceptTerms, setAcceptTerms] = useState(false);
  const [acceptPrivacy, setAcceptPrivacy] = useState(false);
  const [confirmAdult, setConfirmAdult] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [declined, setDeclined] = useState(false);
  // Versões em vigor quando a tela abriu; o servidor recusa o aceite se mudarem antes do clique.
  const terms = useApi<Shown>('/policies/terms');
  const privacy = useApi<Shown>('/policies/privacy');
  const cancellation = useApi<Shown>('/policies/cancellation');
  const documents = terms.data && privacy.data && cancellation.data
    ? { terms: terms.data.text_hash, privacy: privacy.data.text_hash, cancellation: cancellation.data.text_hash }
    : null;
  const loadError = terms.error || privacy.error || cancellation.error;
  const reloadDocuments = () => { terms.reload(); privacy.reload(); cancellation.reload(); };

  useEffect(() => {
    if (loading) return;
    if (!me) {
      router.replace('/entrar');
    } else if (!me.terms_pending) {
      router.replace(destination());
    }
  }, [loading, me, router]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy || !documents) return;
    setError('');
    if (!acceptTerms || !acceptPrivacy || !confirmAdult) {
      setError('Aceite os Termos de Uso, a Política de Privacidade e confirme ter 18 anos ou mais para continuar.');
      return;
    }
    setBusy(true);
    try {
      await post('/me/accept-terms', { accept_terms: acceptTerms, accept_privacy: acceptPrivacy, confirm_adult: confirmAdult, documents });
      await refresh();
      router.push(destination());
    } catch (err) {
      if (err instanceof ApiError && err.code === 'outdated_terms') {
        // O aceite marcado era do texto anterior: a pessoa relê e marca de novo.
        setAcceptTerms(false);
        setAcceptPrivacy(false);
        reloadDocuments();
      }
      setError(err instanceof ApiError ? err.message : 'Não foi possível registrar o aceite. Tente novamente.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthCard
      title="Aceite os termos para continuar"
      subtitle="Para fazer novas reservas, leia e aceite os documentos vigentes abaixo."
    >
      {error && <Alert kind="error">{error}</Alert>}
      <BlockError what="os documentos vigentes" error={loadError} onRetry={reloadDocuments} />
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
        <BusyButton type="submit" className="btn primary block" busy={busy} busyLabel="Salvando…" disabled={busy || !documents || !acceptTerms || !acceptPrivacy || !confirmAdult}>
          Li e aceito
        </BusyButton>
        <button type="button" className="btn block" disabled={busy} aria-expanded={declined} onClick={() => setDeclined((v) => !v)}>
          Não concordo
        </button>
      </form>
      {declined && (
        <div className="stack">
          <Alert kind="info" inline>
            Sem o aceite, não é possível fazer novas reservas. Suas reservas confirmadas, sessões,{' '}
            <Link className="link-purple" href="/suporte">suporte</Link> e reembolsos continuam disponíveis. Se preferir
            encerrar a conta, use a opção abaixo. Antes, veja suas{' '}
            <Link className="link-purple" href="/sessoes">reservas</Link>.
          </Alert>
          <AccountDeletion closeLabel="Voltar ao aceite" onDefinePassword={() => router.push('/perfil')} />
        </div>
      )}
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
