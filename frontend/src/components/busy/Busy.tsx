'use client';
import LogoIcon from '@/components/LogoIcon';
import { ModalShell } from '@/components/ui';
import { useBusy } from './useBusy';
import styles from './Busy.module.css';

/** Nível 1: giro no próprio botão. Quem chama continua dono do `disabled` (é ele que evita o duplo envio). */
export function BusyButton({ busy, busyLabel, children, type = 'button', ...props }:
  React.ButtonHTMLAttributes<HTMLButtonElement> & { busy: boolean; busyLabel: string }) {
  const { visible } = useBusy(busy);
  return <button {...props} type={type} aria-busy={busy || undefined}>
    {visible ? <><span className={styles.spinner} aria-hidden="true" />{busyLabel}</> : children}
  </button>;
}

type OverlayProps = {
  active: boolean;
  /** 2: cartão central que não bloqueia a tela. 3: bloqueio total, só para ação crítica. */
  level: 2 | 3;
  title: string;
  /** Estado real da ação; sem rodízio de frases. */
  message: string;
  /** Só quando interromper for seguro. Aparece junto do aviso de demora. */
  onCancel?: () => void;
};

export function BusyOverlay({ active, level, title, message, onCancel }: OverlayProps) {
  const { visible, slow } = useBusy(active);
  if (!visible) return level === 2 ? <div role="status" /> : null;

  const body = <div className={styles.body}>
    <span className={styles.ring}><LogoIcon className={styles.logo} /></span>
    <p className={styles.message} role="status">{message}</p>
    <span className={styles.bar} aria-hidden="true"><i /></span>
    {slow && <p className={styles.slow} role="status">Está demorando mais que o normal.
      {level === 3 && !onCancel && ' Aguarde e não feche esta página.'}</p>}
    {slow && onCancel && <button type="button" className={`btn ${styles.cancel}`} onClick={onCancel}>Cancelar</button>}
  </div>;

  if (level === 2) return <div className={`card ${styles.floating}`}><b>{title}</b>{body}</div>;
  // Sem botão de fechar e sem Esc: a ação crítica não pode ser abandonada pela metade.
  return <ModalShell title={title} onClose={() => {}} showCloseButton={false} compact>{body}</ModalShell>;
}
