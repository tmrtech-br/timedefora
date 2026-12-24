'use client';
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import MfaForm from '@/components/mfa/MfaForm';
import { ModalShell } from '@/components/ui';
import { useAuth } from '@/lib/auth';
import styles from './MfaDialog.module.css';

/** Segundo fator numa janela por cima da tela atual, que não perde o que já foi preenchido. */
export default function MfaDialog({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const { me, refresh } = useAuth();
  // O título não muda quando a ativação termina e os códigos de recuperação aparecem.
  const [enabled] = useState(Boolean(me?.mfa_enabled));
  const [showingCodes, setShowingCodes] = useState(false);
  useEffect(() => { void refresh(); }, [refresh]);
  // Com os códigos na tela, fechar os perderia para sempre: só "Continuar" sai.
  return createPortal(
    <ModalShell title={enabled ? 'Confirmar autenticação em dois fatores' : 'Ativar autenticação em dois fatores'}
      onClose={onClose} allowEscape={!showingCodes} showCloseButton={!showingCodes} className={styles.window}>
      <div className="stack">
        <p className="small muted">Use o autenticador da sua conta Time de Fora. Não é o código da Sony.</p>
        <MfaForm onDone={onDone} onRecoveryCodes={() => setShowingCodes(true)} />
      </div>
    </ModalShell>, document.body);
}
