'use client';
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { CircleAlert, CircleCheckBig, Link2Off, MailCheck, RefreshCw } from 'lucide-react';
import { BusyButton } from '@/components/busy/Busy';
import { Alert, Skeleton } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { isDefinitiveInvalidLinkError } from '@/lib/streamerApplication';
import { ApplicationSummary, type ConfirmPreview } from './ApplicationSummary';
import styles from './confirm.module.css';

type ViewState = 'loading' | 'ready' | 'invalid' | 'temporary_error' | 'already_confirmed' | 'confirmed';

const failed = (cause: unknown) =>
  cause instanceof ApiError ? cause.message : 'Sem conexão com o servidor. Confira sua internet e tente de novo.';

/** Card 601 / Card 611: o link do e-mail traz o código depois do `#`, que não vai para os registros do servidor. */
export default function Page() {
  const [token, setToken] = useState('');
  const [preview, setPreview] = useState<ConfirmPreview | null>(null);
  const [status, setStatus] = useState<ViewState>('loading');
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [announcement, setAnnouncement] = useState('');
  const headingRef = useRef<HTMLHeadingElement>(null);
  const moveFocusRef = useRef(false);

  useEffect(() => {
    let active = true;
    const code = (new URLSearchParams(window.location.hash.slice(1)).get('codigo') ?? '').trim();
    if (!code || code.length < 20 || code.length > 100) {
      setError('Este link está incompleto. Abra o link direto do e-mail.');
      setStatus('invalid');
      return;
    }
    setToken(code);
    setStatus('loading');
    setError('');
    post<ConfirmPreview>('/streamer-applications/confirm/preview', { token: code })
      .then((found) => {
        if (!active) return;
        setPreview(found);
        if (found.confirmed) {
          setStatus('already_confirmed');
          setAnnouncement('E-mail já confirmado anteriormente.');
        } else {
          setStatus('ready');
        }
      })
      .catch((cause) => {
        if (!active) return;
        const message = failed(cause);
        setError(message);
        setStatus(isDefinitiveInvalidLinkError(cause) ? 'invalid' : 'temporary_error');
      });
    return () => {
      active = false;
    };
  }, [attempt]);

  useEffect(() => {
    if (!moveFocusRef.current || status === 'loading') return;
    moveFocusRef.current = false;
    headingRef.current?.focus();
  }, [status]);

  // Só o clique confirma: programas que abrem links de e-mail não confirmam nada sozinhos.
  const confirm = async () => {
    setBusy(true);
    setError('');
    try {
      await post('/streamer-applications/confirm', { token });
      moveFocusRef.current = true;
      setAnnouncement('E-mail confirmado. Se os dados puderem ser analisados, respondemos por e-mail. Não é preciso fazer mais nada.');
      setStatus('confirmed');
    } catch (cause) {
      setError(failed(cause));
      if (isDefinitiveInvalidLinkError(cause)) {
        moveFocusRef.current = true;
        setStatus('invalid');
      }
    } finally {
      setBusy(false);
    }
  };

  const retry = () => {
    moveFocusRef.current = true;
    setAttempt((n) => n + 1);
  };

  const liveRegion = (
    <div className="sr-only" role="status" aria-live="polite" aria-atomic="true">
      {announcement}
    </div>
  );

  if (status === 'confirmed' || status === 'already_confirmed') {
    const already = status === 'already_confirmed';
    return (
      <div className={styles.wrap}>
        {liveRegion}
        <section className={`card ${styles.shell} ${styles.shellSuccess}`}>
          <header className={styles.head}>
            <span className={`${styles.badge} ${styles.badgeSuccess}`} aria-hidden="true">
              <CircleCheckBig size={22} />
            </span>
            <div className={styles.headCopy}>
              <h1 ref={headingRef} tabIndex={-1} className={styles.title}>
                {already ? 'E-mail já confirmado' : 'E-mail confirmado'}
              </h1>
              <p className={styles.lead}>
                {already
                  ? 'Este link já foi confirmado anteriormente. Se os dados puderem ser analisados, respondemos por e-mail. Não é preciso fazer mais nada.'
                  : 'Se os dados puderem ser analisados, respondemos por e-mail. Não é preciso fazer mais nada.'}
              </p>
            </div>
          </header>
          {preview && <ApplicationSummary preview={preview} />}
          <div className={styles.actions}>
            <Link className={`btn primary ${styles.primaryAction}`} href="/">Voltar ao início</Link>
          </div>
          <footer className={styles.footer}>
            <Link className={styles.secondaryLink} href="/parceiro-streamer">Enviar uma nova candidatura</Link>
          </footer>
        </section>
      </div>
    );
  }

  if (status === 'temporary_error') {
    return (
      <div className={styles.wrap}>
        {liveRegion}
        <section className={`card ${styles.shell} ${styles.shellWarn}`}>
          <header className={styles.head}>
            <span className={`${styles.badge} ${styles.badgeWarn}`} aria-hidden="true">
              <CircleAlert size={22} />
            </span>
            <div className={styles.headCopy}>
              <h1 ref={headingRef} tabIndex={-1} className={styles.title}>Confirmar candidatura</h1>
              <p className={styles.lead}>Não foi possível consultar os dados agora. Seu link pode continuar válido.</p>
            </div>
          </header>
          <Alert inline kind="error">{error}</Alert>
          <div className={styles.actions}>
            <button type="button" className={`btn primary ${styles.primaryAction}`} onClick={retry}>
              <RefreshCw size={18} aria-hidden="true" />
              Tentar novamente
            </button>
          </div>
          <footer className={styles.footer}>
            <Link className={styles.secondaryLink} href="/parceiro-streamer">Enviar uma nova candidatura</Link>
          </footer>
        </section>
      </div>
    );
  }

  if (status === 'invalid') {
    return (
      <div className={styles.wrap}>
        {liveRegion}
        <section className={`card ${styles.shell} ${styles.shellError}`}>
          <header className={styles.head}>
            <span className={`${styles.badge} ${styles.badgeError}`} aria-hidden="true">
              <Link2Off size={22} />
            </span>
            <div className={styles.headCopy}>
              <h1 ref={headingRef} tabIndex={-1} className={styles.title}>Link indisponível</h1>
              <p className={styles.lead}>Não foi possível carregar os dados desta candidatura.</p>
            </div>
          </header>
          <Alert inline kind="error">{error}</Alert>
          <div className={styles.actions}>
            <Link className={`btn primary ${styles.primaryAction}`} href="/parceiro-streamer">Enviar uma nova candidatura</Link>
          </div>
          <footer className={styles.footer}>
            <Link className={styles.secondaryLink} href="/">Voltar ao início</Link>
          </footer>
        </section>
      </div>
    );
  }

  if (status === 'loading') {
    return (
      <div className={styles.wrap}>
        {liveRegion}
        <section className={`card ${styles.shell}`} aria-busy="true">
          <header className={styles.head}>
            <span className={styles.badge} aria-hidden="true">
              <MailCheck size={22} />
            </span>
            <div className={styles.headCopy}>
              <h1 ref={headingRef} tabIndex={-1} className={styles.title}>Confirmar candidatura</h1>
              <p className={styles.lead}>Carregando os dados da candidatura…</p>
            </div>
          </header>
          <div className={styles.skeletonStack} aria-hidden="true">
            <Skeleton h={46} />
            <div className={styles.skeletonRow}>
              <Skeleton h={38} w={38} />
              <div className={styles.skeletonLines}>
                <Skeleton h={12} w="28%" />
                <Skeleton h={18} w="64%" />
              </div>
            </div>
            <div className={styles.skeletonRow}>
              <Skeleton h={38} w={38} />
              <div className={styles.skeletonLines}>
                <Skeleton h={12} w="36%" />
                <Skeleton h={18} w="86%" />
              </div>
            </div>
            <Skeleton h={48} />
          </div>
          <footer className={styles.footer}>
            <Link className={styles.secondaryLink} href="/parceiro-streamer">Enviar uma nova candidatura</Link>
          </footer>
        </section>
      </div>
    );
  }

  return (
    <div className={styles.wrap}>
      {liveRegion}
      <section className={`card ${styles.shell}`}>
        <header className={styles.head}>
          <span className={styles.badge} aria-hidden="true">
            <MailCheck size={22} />
          </span>
          <div className={styles.headCopy}>
            <h1 ref={headingRef} tabIndex={-1} className={styles.title}>Confirmar candidatura</h1>
            <p className={styles.lead}>Confira os dados abaixo antes de confirmar o seu e-mail.</p>
          </div>
        </header>
        <Alert inline kind="info">Se não foi você que enviou, apenas feche esta página.</Alert>
        {preview && <ApplicationSummary preview={preview} />}
        {error && <Alert inline kind="error">{error}</Alert>}
        <div className={styles.actions}>
          <BusyButton
            className={`btn primary ${styles.primaryAction}`}
            busy={busy}
            busyLabel="Confirmando…"
            disabled={busy}
            onClick={confirm}
          >
            <MailCheck size={18} aria-hidden="true" />
            Confirmar meu e-mail
          </BusyButton>
        </div>
        <footer className={styles.footer}>
          <Link className={styles.secondaryLink} href="/parceiro-streamer">Enviar uma nova candidatura</Link>
        </footer>
      </section>
    </div>
  );
}
