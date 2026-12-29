'use client';
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { BusyButton } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';
import { Alert, BlockError, Skeleton } from '@/components/ui';
import { post } from '@/lib/api';
import { useApi } from '@/lib/hooks';

type View = { enabled: boolean; status: 'pending' | 'restricted' | 'active' | null };
const TEXT = {
  pending: ['warn', 'Pendente: falta concluir o cadastro. O repasse atual por Pix não muda.'],
  restricted: ['warn', 'Restrito: o Stripe ainda pede informações ou está conferindo. O repasse atual por Pix não muda.'],
  active: ['ok', 'Ativo: cadastro concluído no Stripe de teste.'],
} as const;

/** Card 597 (pacote 2): cadastro de quem recebe, no Stripe de teste. `compact` some quando não se aplica. */
export default function StripeOnboarding({ compact = false, returned = false, renew = false }: { compact?: boolean; returned?: boolean; renew?: boolean }) {
  const { data, error, reload } = useApi<View>('/me/stripe-account');
  const { isActing, act } = useActing();
  const [failure, setFailure] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);
  const [code, setCode] = useState('');
  const handled = useRef(false);

  const guard = (key: string, task: () => Promise<void>) => act(key, async () => {
    setFailure(null);
    try { await task(); } catch (e) { setFailure(e instanceof Error ? e.message : 'Não foi possível abrir o cadastro.'); }
  });
  // Só a sessão não basta para definir quem recebe: cada link pede um código enviado ao e-mail.
  const sendCode = () => guard('code', async () => {
    await post('/me/stripe-account/code');
    setCode('');
    setAsking(true);
  });
  const open = () => guard('link', async () => {
    const { url } = await post<{ url: string }>('/me/stripe-account/link', { code });
    window.location.assign(url);
  });

  useEffect(() => {
    // Volta do Stripe: relê a conta, uma vez só.
    if (compact || !data?.enabled || handled.current || !returned) return;
    handled.current = true;
    void post('/me/stripe-account/sync?returned=true').then(() => reload(), (e: Error) => setFailure(e.message));
  });

  if (compact && !data?.enabled) return null;
  if (error) return <BlockError what="o cadastro de recebimento" error={error} onRetry={() => void reload()} />;
  if (!data) return <Skeleton h={90} />;
  if (!data.enabled || !data.status) return <p className="muted">Não há cadastro de recebimento pendente para a sua conta.</p>;
  const [kind, text] = TEXT[data.status];
  return <div className="card stack">
    <h2 style={{ margin: 0 }}>Cadastro para receber (Stripe, teste)</h2>
    <Alert inline kind={kind}>{text}</Alert>
    {failure && <Alert inline kind="error">{failure}</Alert>}
    {data.status !== 'active' && <>
      <p className="small muted">Você informa CPF, conta bancária, aceite dos termos e a selfie direto no Stripe. A Time de Fora não guarda esses dados.</p>
      {renew && !asking && <p className="small">O link anterior venceu. Peça um novo código para continuar.</p>}
      {asking && <form className="stack" onSubmit={(e) => { e.preventDefault(); void open(); }}>
        <label className="stack">Código enviado ao seu e-mail (8 dígitos, vale 5 minutos)
          <input className="input" style={{ minHeight: 44, maxWidth: 220 }} inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{8}" minLength={8} maxLength={8} required value={code} onChange={(e) => setCode(e.target.value)} />
        </label>
        <div className="row">
          <BusyButton type="submit" className="btn primary" style={{ minHeight: 44 }} busy={isActing('link')} busyLabel="Abrindo…">Abrir o cadastro no Stripe</BusyButton>
          <BusyButton type="button" className="btn" style={{ minHeight: 44 }} busy={isActing('code')} busyLabel="Enviando…" onClick={() => void sendCode()}>Enviar outro código</BusyButton>
        </div>
      </form>}
      <div className="row">
        {!asking && <BusyButton className="btn primary" style={{ minHeight: 44 }} busy={isActing('code')} busyLabel="Enviando código…" onClick={() => void sendCode()}>Completar cadastro no Stripe</BusyButton>}
        {compact && <Link className="btn" style={{ minHeight: 44 }} href="/recebimentos">Ver situação</Link>}
      </div>
    </>}
  </div>;
}
