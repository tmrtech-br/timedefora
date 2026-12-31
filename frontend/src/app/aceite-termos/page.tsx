'use client';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useEffect, useState } from 'react';
import AuthCard from '@/components/AuthCard';
import RestrictedRights from '@/components/RestrictedRights';
import { Alert, BlockError } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { safeNextPath, useAuth } from '@/lib/auth';
import { useApi } from '@/lib/hooks';
import styles from '@/components/Restricted.module.css';
import { BusyButton } from '@/components/busy/Busy';

// Lido no navegador: volta para a página que pediu o aceite (ex.: a reserva).
const destination = () => {
  const next = new URLSearchParams(window.location.search).get('proximo');
  return safeNextPath(next && next + window.location.hash);
};

type Shown = { text_hash: string };

const DOC_LINK = { className: 'link-purple', target: '_blank', rel: 'noopener noreferrer' };

export default function AceiteTermosPage() {
  const router = useRouter();
  const { me, loading, refresh } = useAuth();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  // Quem chega aqui por ter tentado usar o site vê "Acesso restrito".
  const [blocked, setBlocked] = useState(false);
  useEffect(() => { setBlocked(new URLSearchParams(window.location.search).has('proximo')); }, []);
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

  // Um clique aceita os três documentos e declara a maioridade, como a frase acima do botão informa.
  async function accept() {
    if (busy || !documents) return;
    setError('');
    setBusy(true);
    try {
      await post('/me/accept-terms', { accept_terms: true, accept_privacy: true, confirm_adult: true, documents });
      await refresh();
      router.push(destination());
    } catch (err) {
      if (err instanceof ApiError && err.code === 'outdated_terms') reloadDocuments();
      setError(err instanceof ApiError ? err.message : 'Não foi possível registrar o aceite. Tente novamente.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <AuthCard title={blocked ? 'Acesso restrito' : me?.terms_update ? 'Nossos termos mudaram' : 'Aceite os termos para usar a timedefora'}>
        <Alert inline kind="warn">
          <span><b>Sem aceitar os termos, você não consegue usar o sistema.</b> Jogos, reservas, sessões e pagamentos ficam bloqueados.</span>
        </Alert>
        {error && <Alert inline kind="error">{error}</Alert>}
        <BlockError what="os documentos vigentes" error={loadError} onRetry={reloadDocuments} />
        {!!me?.terms_changes?.length && <section className={styles.changes} aria-labelledby="terms-changes">
          <h2 id="terms-changes">O que mudou</h2>
          <ul>{me.terms_changes.map((line) => <li key={line}>{line}</li>)}</ul>
        </section>}
        <p className={styles.phrase}>
          Ao clicar em <b>Aceitar</b>, declaro ter 18 anos ou mais e aceito os{' '}
          <Link href="/termos" {...DOC_LINK}>Termos de Uso</Link>, a{' '}
          <Link href="/privacidade" {...DOC_LINK}>Política de Privacidade</Link> e a{' '}
          <Link href="/politica-cancelamento" {...DOC_LINK}>Política de Cancelamento e reembolso</Link>.
        </p>
        <BusyButton type="button" className="btn primary block" busy={busy} busyLabel="Salvando…" disabled={busy || !documents} onClick={accept}>
          Aceitar
        </BusyButton>
        <p className="small muted" style={{ textAlign: 'center', margin: 0 }}>
          Guardamos a versão de cada documento, a data, a hora e o seu endereço de IP.
        </p>
      </AuthCard>
      <RestrictedRights />
    </div>
  );
}
