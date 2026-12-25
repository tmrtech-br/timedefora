'use client';
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { PayoutForm } from '@/components/owner/PayoutForm';
import { toast } from '@/components/Toaster';
import { ModalShell } from '@/components/ui';
import styles from './PixDialog.module.css';

/** Chave Pix numa janela por cima do cadastro do console, que não perde a etapa. */
export default function PixDialog({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const [busy, setBusy] = useState(false);
  // Com o pedido em andamento a janela não fecha (card 506). O Esc repetido fecharia o <dialog> mesmo com o `cancel` recusado.
  useEffect(() => {
    if (!busy) return;
    const block = (event: KeyboardEvent) => { if (event.key === 'Escape') event.preventDefault(); };
    window.addEventListener('keydown', block, true);
    return () => window.removeEventListener('keydown', block, true);
  }, [busy]);
  return createPortal(
    <ModalShell title="Cadastrar chave Pix" onClose={() => { if (!busy) onClose(); }} allowEscape className={styles.window}>
      <div className="stack">
        <p className="small muted">Os repasses são feitos apenas por Pix. A chave precisa estar em seu nome.</p>
        <PayoutForm onBusy={setBusy} onSaved={() => { toast('ok', 'Chave Pix salva.'); onClose(); onSaved(); }} />
      </div>
    </ModalShell>, document.body);
}
