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
  const [locked, setLocked] = useState(false);
  useEffect(() => { void refresh(); }, [refresh]);
  // Durante a ativação e com os códigos na tela, fechar os perderia para sempre: só "Continuar" sai.
  // O navegador fecha um <dialog> no Esc repetido mesmo com o `cancel` recusado; barrar a tecla evita isso.
  useEffect(() => {
    if (!locked) return;
    const block = (event: KeyboardEvent) => { if (event.key === 'Escape') event.preventDefault(); };
    window.addEventListener('keydown', block, true);
    return () => window.removeEventListener('keydown', block, true);
  }, [locked]);
  return createPortal(
    <ModalShell title={enabled ? 'Confirmar autenticação em dois fatores' : 'Ativar autenticação em dois fatores'}
      onClose={onClose} allowEscape={!locked} showCloseButton={!locked} className={styles.window}>
      <div className="stack">
        <p className="small muted">Use o autenticador da sua conta Time de Fora. Não é o código da Sony.</p>
        <MfaForm onDone={onDone} onLockChange={setLocked} />
      </div>
    </ModalShell>, document.body);
}
