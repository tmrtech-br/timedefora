'use client';

import { useId } from 'react';
import { Landmark, TriangleAlert } from 'lucide-react';
import { Alert, ModalShell } from '@/components/ui';
import { useApi } from '@/lib/hooks';
import { COOLDOWN_LIVE_PROPS, cooldownAnnouncement, cooldownLabel, NOTICE_COOLDOWN_SECONDS, useCooldown } from '@/lib/useCooldown';
import styles from './PayoutGate.module.css';

/** Card 676: console novo só com o recebimento configurado (o servidor recusa com `payout_setup_required`). */

/** `enabled` falso (visão da equipe) não consulta nada. */
export function usePayoutSetup(enabled = true) {
  const pix = useApi<{ kind?: string } | null>(enabled ? '/owner/payout-destination' : null);
  const stripe = useApi<{ enabled: boolean; status: string | null }>(enabled ? '/me/stripe-account' : null);
  const restricted = stripe.data?.status === 'restricted';
  // O Stripe só é pedido quando está habilitado para a conta.
  const stripeMissing = Boolean(stripe.data?.enabled) && stripe.data?.status !== 'active';
  const pixMissing = pix.data?.kind !== 'pix';
  const missing = [
    ...(pixMissing ? [{ name: 'Chave Pix', status: 'Falta', text: 'É a chave que recebe o dinheiro do aluguel.' }] : []),
    ...(stripeMissing ? [{ name: 'Cadastro no Stripe', status: restricted ? 'Pendente' : 'Falta',
      text: 'Cadastro extra pedido para a sua conta. Não substitui a chave Pix.' }] : []),
  ];
  const loading = pix.loading || stripe.loading;
  const error = pix.error ?? stripe.error;
  return {
    missing,
    hint: pixMissing && stripeMissing ? 'Falta a chave Pix e o cadastro no Stripe.'
      : pixMissing ? 'Falta cadastrar a chave Pix.' : 'Falta concluir o cadastro no Stripe.',
    loading,
    error,
    ready: enabled && !loading && !error && !missing.length,
    reload: () => { void pix.reload(); void stripe.reload(); },
  };
}

export type PayoutSetupState = ReturnType<typeof usePayoutSetup>;

/** Aberta ao entrar em Cadastro enquanto faltar algo. */
export function PayoutModal({ missing, onClose, onAccept }: {
  missing: PayoutSetupState['missing']; onClose: () => void; onAccept: () => void;
}) {
  const reasonId = useId();
  const remaining = useCooldown(NOTICE_COOLDOWN_SECONDS);
  return <ModalShell title="Configure o recebimento primeiro" onClose={onClose} closeButtonClassName={`sm ${styles.close}`}
    allowEscape describedBy={reasonId}>
    <div className={styles.intro}>
      <div className={styles.cols}>
        <section className={styles.col}>
          <span className={styles.icon} aria-hidden="true"><Landmark size={22} /></span>
          <h3>Por que é obrigatório</h3>
          <p id={reasonId}>Você só recebe se o recebimento estiver configurado. Sem isso, não temos para onde enviar o
            dinheiro do aluguel. Por isso o cadastro de console só abre depois.</p>
        </section>
        <section className={`${styles.col} ${styles.warn}`}>
          <span className={styles.icon} aria-hidden="true"><TriangleAlert size={22} /></span>
          <h3>O que falta</h3>
          <ul className={styles.missing}>
            {missing.map((item) => <li key={item.name} className={styles.missingItem}>
              <span className={`pill amber ${styles.status}`}>{item.status}</span>
              <div className={styles.missingDetail}><b>{item.name}</b><span>{item.text}</span></div>
            </li>)}
          </ul>
        </section>
      </div>
      <span {...COOLDOWN_LIVE_PROPS}>{cooldownAnnouncement('Entendi', remaining)}</span>
      <div className={styles.foot}><button type="button" className="btn primary" disabled={remaining > 0} onClick={onAccept}>{cooldownLabel('Entendi', remaining)}</button></div>
    </div>
  </ModalShell>;
}

/** Aviso curto no Resumo do portal. */
export function PayoutNotice() {
  const { ready, loading, error } = usePayoutSetup();
  if (loading || error || ready) return null;
  return <Alert inline kind="warn">
    <span>Antes de cadastrar o console, configure seu recebimento. <a className="link-purple" href="#recebimento">Ir para Configurações de recebimento</a></span>
  </Alert>;
}
