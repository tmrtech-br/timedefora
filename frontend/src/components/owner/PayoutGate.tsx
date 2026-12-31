'use client';

import { Alert, ErrorBox, Loading } from '@/components/ui';
import { useApi } from '@/lib/hooks';

/** Card 676: console novo só com o recebimento configurado (o servidor recusa com `payout_setup_required`). */
const TITLE = 'Antes de cadastrar o console, configure seu recebimento';

function usePayoutSetup() {
  const pix = useApi<{ kind?: string } | null>('/owner/payout-destination');
  const stripe = useApi<{ enabled: boolean; status: string | null }>('/me/stripe-account');
  const hasPix = pix.data?.kind === 'pix';
  // O Stripe só entra na conta quando está habilitado para ela.
  const stripeListed = Boolean(stripe.data?.enabled);
  const stripeActive = stripe.data?.status === 'active';
  const items = [
    { name: 'Pix', done: hasPix, state: hasPix ? 'cadastrado' : 'falta cadastrar', href: '#recebimento', action: 'Cadastrar chave Pix' },
    ...(stripeListed ? [{ name: 'Stripe', done: stripeActive,
      state: stripeActive ? 'ativo' : stripe.data?.status === 'restricted' ? 'pendente' : 'falta concluir',
      href: '/recebimentos', action: 'Abrir cadastro Stripe' }] : []),
  ];
  return {
    items,
    ready: items.every((item) => item.done),
    loading: pix.loading || stripe.loading,
    error: pix.error ?? stripe.error,
    reload: () => { void pix.reload(); void stripe.reload(); },
  };
}

/** No lugar do formulário do console novo enquanto faltar algo. */
export function PayoutGate({ children }: { children: React.ReactNode }) {
  const { items, ready, loading, error, reload } = usePayoutSetup();
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (loading) return <Loading />;
  if (ready) return <>{children}</>;
  return <Alert inline kind="warn">
    <div className="stack" style={{ gap: 8 }}>
      <b>{TITLE}</b>
      <ul className="stack" style={{ gap: 8, margin: 0, padding: 0, listStyle: 'none' }}>
        {items.map((item) => <li key={item.name} className="row" style={{ gap: 8, alignItems: 'center' }}>
          <span><b>{item.name}:</b> {item.state}</span>
          {!item.done && <a className="btn sm" href={item.href}>{item.action}</a>}
        </li>)}
      </ul>
      <div className="row"><a className="btn primary" href="#recebimento">Ir para Configurações de recebimento</a></div>
    </div>
  </Alert>;
}

/** Aviso curto no portal (Resumo e lista de cadastros). */
export function PayoutNotice() {
  const { ready, loading, error } = usePayoutSetup();
  if (loading || error || ready) return null;
  return <Alert inline kind="warn">
    <span>{TITLE}. <a className="link-purple" href="#recebimento">Ir para Configurações de recebimento</a></span>
  </Alert>;
}
