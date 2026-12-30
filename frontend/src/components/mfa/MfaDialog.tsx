'use client';
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import MfaForm from '@/components/mfa/MfaForm';
import { ModalShell } from '@/components/ui';
import { useAuth } from '@/lib/auth';
import { useKeepOpen } from '@/components/useKeepOpen';
import styles from './MfaDialog.module.css';

/** Segundo fator numa janela por cima da tela atual, que não perde o que já foi preenchido. */
export default function MfaDialog({
  onClose,
  onDone,
  linkedStreamer = false,
  subtitle = 'Use o autenticador da sua conta Time de Fora. Não é o código da Sony.',
}: {
  onClose: () => void;
  onDone: () => void;
  linkedStreamer?: boolean;
  subtitle?: string;
}) {
  const { me, refresh } = useAuth();
  // O título não muda quando a ativação termina e os códigos de recuperação aparecem.
  const [enabled] = useState(Boolean(me?.mfa_enabled));
  const [locked, setLocked] = useState(false);
  useEffect(() => { void refresh(); }, [refresh]);
  // Com pedido em andamento ou códigos na tela, fechar os perderia: só "Continuar" sai depois da ativação.
  const content = useKeepOpen(locked);
  return createPortal(
    <ModalShell title={enabled ? 'Confirmar autenticação em dois fatores' : 'Ativar autenticação em dois fatores'}
      onClose={onClose} allowEscape={!locked} showCloseButton={!locked} className={styles.window}>
      <div ref={content} className="stack" data-own-save>
        <p className="small muted">{subtitle}</p>
        <MfaForm onDone={onDone} onLockChange={setLocked} linkedStreamer={linkedStreamer} />
      </div>
    </ModalShell>, document.body);
}
