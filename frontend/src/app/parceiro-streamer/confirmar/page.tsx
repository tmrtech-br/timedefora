'use client';
import Link from 'next/link';
import { useEffect, useState } from 'react';
import { CircleCheckBig } from 'lucide-react';
import { BusyButton } from '@/components/busy/Busy';
import { Alert, Skeleton } from '@/components/ui';
import { ApiError, post } from '@/lib/api';
import styles from '../page.module.css';

type Preview = { name: string; channel_url: string; confirmed: boolean };

const failed = (cause: unknown) => cause instanceof ApiError ? cause.message : 'Sem conexão com o servidor. Confira sua internet e tente de novo.';

/** Card 601: o link do e-mail traz o código depois do `#`, que não vai para os registros do servidor. */
export default function Page() {
  const [token, setToken] = useState('');
  const [preview, setPreview] = useState<Preview | null>(null);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const code = new URLSearchParams(window.location.hash.slice(1)).get('codigo') ?? '';
    if (!code) { setError('Este link está incompleto. Abra o link direto do e-mail.'); return; }
    setToken(code);
    post<Preview>('/streamer-applications/confirm/preview', { token: code })
      .then((found) => { setPreview(found); setDone(found.confirmed); })
      .catch((cause) => setError(failed(cause)));
  }, []);

  // Só o clique confirma: programas que abrem links de e-mail não confirmam nada sozinhos.
  const confirm = async () => {
    setBusy(true); setError('');
    try { await post('/streamer-applications/confirm', { token }); setDone(true); }
    catch (cause) { setError(failed(cause)); }
    finally { setBusy(false); }
  };

  if (done) {
    return <section className={`card stack ${styles.done}`} role="status">
      <CircleCheckBig size={44} aria-hidden />
      <h1>E-mail confirmado</h1>
      <p>Se os dados puderem ser analisados, respondemos por e-mail. Não é preciso fazer mais nada.</p>
      <Link className="btn" href="/">Voltar ao início</Link>
    </section>;
  }
  return <section className={`card stack ${styles.confirm}`}>
    <h1>Confirmar candidatura</h1>
    {error && <Alert inline kind="error">{error}</Alert>}
    {!preview && !error && <Skeleton h={90} />}
    {preview && <>
      <p>Confira os dados. Se não foi você que enviou, apenas feche esta página.</p>
      <p><b>{preview.name}</b><br />{preview.channel_url}</p>
      <BusyButton className="btn primary" busy={busy} busyLabel="Confirmando…" disabled={busy} onClick={confirm}>Confirmar meu e-mail</BusyButton>
    </>}
    <Link className="link-purple" href="/parceiro-streamer">Enviar uma nova candidatura</Link>
  </section>;
}
