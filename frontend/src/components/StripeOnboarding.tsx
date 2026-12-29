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
  pending: ['warn', 'Pendente: falta concluir o cadastro. Os valores ficam acumulados até lá.'],
  restricted: ['warn', 'Restrito: o Stripe ainda pede informações ou está conferindo. Os valores ficam acumulados até liberar.'],
  active: ['ok', 'Ativo: cadastro concluído. Você está apto a receber os repasses.'],
} as const;

/** Card 597 (pacote 2): cadastro de quem recebe, no Stripe de teste. `compact` some quando não se aplica. */
export default function StripeOnboarding({ compact = false, returned = false, renew = false }: { compact?: boolean; returned?: boolean; renew?: boolean }) {
  const { data, error, reload } = useApi<View>('/me/stripe-account');
  const { isActing, act } = useActing();
  const [failure, setFailure] = useState<string | null>(null);
  const handled = useRef(false);

  const open = () => act('link', async () => {
    setFailure(null);
    try {
      const { url } = await post<{ url: string }>('/me/stripe-account/link');
      window.location.assign(url);
    } catch (e) { setFailure(e instanceof Error ? e.message : 'Não foi possível abrir o cadastro.'); }
  });

  useEffect(() => {
    // Volta do Stripe: relê a conta. Link vencido: pede outro. Uma vez só.
    if (compact || !data?.enabled || handled.current || !(returned || renew)) return;
    handled.current = true;
    if (renew) { void open(); return; }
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
      <div className="row">
        <BusyButton className="btn primary" style={{ minHeight: 44 }} busy={isActing('link')} busyLabel="Abrindo…" onClick={() => void open()}>Completar cadastro no Stripe</BusyButton>
        {compact && <Link className="btn" style={{ minHeight: 44 }} href="/recebimentos">Ver situação</Link>}
      </div>
    </>}
  </div>;
}
