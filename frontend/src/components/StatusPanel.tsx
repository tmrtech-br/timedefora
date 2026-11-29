import { AlertTriangle, CheckCircle2, Info, XCircle } from 'lucide-react';
import type { NoticeKind } from '@/components/Toaster';
import styles from './StatusPanel.module.css';

const icons = { ok: CheckCircle2, error: XCircle, warn: AlertTriangle, info: Info };

/**
 * Situação que precisa continuar visível na página (pagamento, prazo, motivo de encerramento).
 * Para avisos passageiros use `Alert` ou `toast`, que somem sozinhos.
 */
export default function StatusPanel({ kind = 'info', title, children, actions }: {
  kind?: NoticeKind; title: string; children?: React.ReactNode; actions?: React.ReactNode;
}) {
  const Icon = icons[kind];
  return (
    <section className={`${styles.panel} ${styles[kind]}`}>
      <Icon className={styles.icon} aria-hidden />
      <div className={styles.body}>
        {/* só o título é anunciado: o conteúdo pode ter um contador que muda a cada segundo */}
        <p className={styles.title} role={kind === 'error' ? 'alert' : 'status'}>{title}</p>
        {children}
        {actions && <div className={styles.actions}>{actions}</div>}
      </div>
    </section>
  );
}
