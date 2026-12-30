'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { CircleCheckBig, Link2, Link2Off, MailCheck, UserRound } from 'lucide-react';
import { BusyButton } from '@/components/busy/Busy';
import { Alert, Skeleton } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import { detectChannelPlatform, type ChannelPlatformKey } from '@/lib/streamerApplication';
import styles from './confirm.module.css';

type Preview = { name: string; channel_url: string; confirmed: boolean };
type ViewState = 'loading' | 'ready' | 'invalid' | 'already_confirmed' | 'confirmed';

const failed = (cause: unknown) =>
  cause instanceof ApiError ? cause.message : 'Sem conexão com o servidor. Confira sua internet e tente de novo.';

function PlatformIcon({ platform }: { platform: ChannelPlatformKey }) {
  const common = {
    width: 18,
    height: 18,
    viewBox: '0 0 24 24',
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 2,
    strokeLinecap: 'round' as const,
    strokeLinejoin: 'round' as const,
    'aria-hidden': true as const,
  };
  if (platform === 'twitch') {
    return (
      <svg {...common}>
        <path d="M5 3h16v11l-4 4h-4l-3 3v-3H5V3Z" />
        <path d="M11 8v4" />
        <path d="M16 8v4" />
      </svg>
    );
  }
  if (platform === 'youtube') {
    return (
      <svg {...common}>
        <rect x="2.5" y="5.5" width="19" height="13" rx="3.5" />
        <path d="m10 9.5 5 2.5-5 2.5v-5Z" fill="currentColor" stroke="none" />
      </svg>
    );
  }
  if (platform === 'kick') {
    return (
      <svg {...common}>
        <rect x="3" y="3" width="18" height="18" rx="4" />
        <path d="M9 7.5v9" />
        <path d="m15.5 7.5-5 4.5 5 4.5" />
      </svg>
    );
  }
  if (platform === 'tiktok') {
    return (
      <svg {...common}>
        <path d="M14 4v10.5a3.5 3.5 0 1 1-2.5-3.35" />
        <path d="M14 4c.8 2.5 2.6 4 5 4" />
      </svg>
    );
  }
  if (platform === 'instagram') {
    return (
      <svg {...common}>
        <rect x="3" y="3" width="18" height="18" rx="5" />
        <circle cx="12" cy="12" r="4" />
        <circle cx="17.5" cy="6.5" r="1" fill="currentColor" stroke="none" />
      </svg>
    );
  }
  return <Link2 size={18} aria-hidden />;
}

function ApplicationSummary({ preview }: { preview: Preview }) {
  const platform = detectChannelPlatform(preview.channel_url);
  return (
    <dl className={styles.details} aria-label="Dados da candidatura">
      <div className={styles.detailRow}>
        <span className={styles.detailIcon} aria-hidden>
          <UserRound size={18} />
        </span>
        <div className={styles.detailBody}>
          <dt className={styles.detailLabel}>Nome</dt>
          <dd className={styles.detailValue}>{preview.name}</dd>
        </div>
      </div>
      <div className={styles.detailRow}>
        <span className={`${styles.detailIcon} ${styles[`platform_${platform.key}`]}`} aria-hidden>
          <PlatformIcon platform={platform.key} />
        </span>
        <div className={styles.detailBody}>
          <div className={styles.detailHead}>
            <dt className={styles.detailLabel}>Link do canal</dt>
            {platform.label && <span className={styles.platformTag}>{platform.label}</span>}
          </div>
          <dd className={`${styles.detailValue} ${styles.detailUrl}`}>{preview.channel_url}</dd>
        </div>
      </div>
    </dl>
  );
}

/** Card 601 / Card 611: o link do e-mail traz o código depois do `#`, que não vai para os registros do servidor. */
export default function Page() {
  const [token, setToken] = useState('');
  const [preview, setPreview] = useState<Preview | null>(null);
  const [status, setStatus] = useState<ViewState>('loading');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const code = new URLSearchParams(window.location.hash.slice(1)).get('codigo') ?? '';
    if (!code) {
      setError('Este link está incompleto. Abra o link direto do e-mail.');
      setStatus('invalid');
      return;
    }
    setToken(code);
    post<Preview>('/streamer-applications/confirm/preview', { token: code })
      .then((found) => {
        setPreview(found);
        setStatus(found.confirmed ? 'already_confirmed' : 'ready');
      })
      .catch((cause) => {
        setError(failed(cause));
        setStatus('invalid');
      });
  }, []);

  // Só o clique confirma: programas que abrem links de e-mail não confirmam nada sozinhos.
  const confirm = async () => {
    setBusy(true);
    setError('');
    try {
      await post('/streamer-applications/confirm', { token });
      setStatus('confirmed');
    } catch (cause) {
      setError(failed(cause));
      if (cause instanceof ApiError && cause.code === 'invalid_link') setStatus('invalid');
    } finally {
      setBusy(false);
    }
  };

  if (status === 'confirmed' || status === 'already_confirmed') {
    const already = status === 'already_confirmed';
    return (
      <div className={styles.wrap}>
        <section className={`card ${styles.shell} ${styles.shellSuccess}`} role="status">
          <header className={styles.head}>
            <span className={`${styles.badge} ${styles.badgeSuccess}`} aria-hidden>
              <CircleCheckBig size={22} />
            </span>
            <div className={styles.headCopy}>
              <h1 className={styles.title}>{already ? 'E-mail já confirmado' : 'E-mail confirmado'}</h1>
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

  if (status === 'invalid') {
    return (
      <div className={styles.wrap}>
        <section className={`card ${styles.shell} ${styles.shellError}`}>
          <header className={styles.head}>
            <span className={`${styles.badge} ${styles.badgeError}`} aria-hidden>
              <Link2Off size={22} />
            </span>
            <div className={styles.headCopy}>
              <h1 className={styles.title}>Link indisponível</h1>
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
        <section className={`card ${styles.shell}`} role="status" aria-busy="true">
          <header className={styles.head}>
            <span className={styles.badge} aria-hidden>
              <MailCheck size={22} />
            </span>
            <div className={styles.headCopy}>
              <h1 className={styles.title}>Confirmar candidatura</h1>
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
      <section className={`card ${styles.shell}`}>
        <header className={styles.head}>
          <span className={styles.badge} aria-hidden>
            <MailCheck size={22} />
          </span>
          <div className={styles.headCopy}>
            <h1 className={styles.title}>Confirmar candidatura</h1>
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
            <MailCheck size={18} aria-hidden />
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
