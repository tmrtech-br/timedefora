'use client';

import { ListChecks, ShieldCheck, TriangleAlert } from 'lucide-react';
import { ModalShell } from '@/components/ui';
import { COOLDOWN_LIVE_PROPS, cooldownAnnouncement, cooldownLabel, NOTICE_COOLDOWN_SECONDS, useCooldown } from '@/lib/useCooldown';
import styles from './PsnSecondaryAccountNotice.module.css';

/** Card 505: orientação exibida antes do cadastro da conta PSN. Só informa: não valida, não grava e não bloqueia. */
export default function PsnSecondaryAccountNotice({ onAccept, onClose }: { onAccept: () => void; onClose: () => void }) {
  const remaining = useCooldown(NOTICE_COOLDOWN_SECONDS);
  return <ModalShell title="Antes de cadastrar a conta PSN" onClose={onClose} closeButtonClassName={`sm ${styles.close}`} allowEscape>
    <div className={styles.intro}>
      <div className={styles.cols}>
        <section className={`${styles.col} ${styles.warn}`}>
          <span className={styles.icon} aria-hidden="true"><ShieldCheck size={22} /></span>
          <h3>Recomendação: use uma conta PSN secundária</h3>
          <p>Não use sua conta principal. Se a Sony bloquear a conta usada aqui, a ideia é que seus jogos comprados e meios de
            pagamento continuem na outra conta. Isso reduz o prejuízo, mas não é garantido.</p>
        </section>
        <section className={styles.col}>
          <span className={styles.icon} aria-hidden="true"><ListChecks size={22} /></span>
          <h3>Como criar</h3>
          <ul>
            <li>Use um e-mail só para ela e seus dados verdadeiros.</li>
            <li>Não cadastre cartão nem coloque saldo na carteira.</li>
            <li>Não compre jogos nem assinaturas nela.</li>
          </ul>
        </section>
        <section className={`${styles.col} ${styles.warn}`}>
          <span className={styles.icon} aria-hidden="true"><TriangleAlert size={22} /></span>
          <h3>Riscos</h3>
          <ul>
            <li>A Sony pode limitar ou bloquear contas e consoles.</li>
            <li>Os termos da Sony restringem o uso comercial.</li>
            <li>O Time de Fora não garante proteção contra bloqueio.</li>
            <li>A responsabilidade pela conta é sua.</li>
            <li>Não garantimos que os jogos digitais da conta principal fiquem disponíveis para a conta secundária pelo
              compartilhamento do console.</li>
          </ul>
        </section>
      </div>
      <span {...COOLDOWN_LIVE_PROPS}>{cooldownAnnouncement('Entendi', remaining)}</span>
      <div className={styles.foot}><button type="button" className="btn primary" disabled={remaining > 0} onClick={onAccept}>{cooldownLabel('Entendi', remaining)}</button></div>
    </div>
  </ModalShell>;
}
