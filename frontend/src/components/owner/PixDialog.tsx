'use client';
import { useState } from 'react';
import { createPortal } from 'react-dom';
import { PayoutForm } from '@/components/owner/PayoutForm';
import { toast } from '@/components/Toaster';
import { ModalShell } from '@/components/ui';
import { useKeepOpen } from '@/components/useKeepOpen';
import styles from './PixDialog.module.css';

/** Chave Pix numa janela por cima do cadastro do console, que não perde a etapa. */
export default function PixDialog({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const [busy, setBusy] = useState(false);
  // Com o pedido em andamento a janela não fecha (cards 506 e 524).
  const content = useKeepOpen(busy);
  return createPortal(
    <ModalShell title="Cadastrar chave Pix" onClose={() => { if (!busy) onClose(); }} allowEscape className={styles.window}>
      <div ref={content} className="stack" data-own-save>
        <p className="small muted">Os repasses são feitos apenas por Pix. A chave precisa estar em seu nome.</p>
        <PayoutForm onBusy={setBusy} onSaved={() => { toast('ok', 'Chave Pix salva.'); onClose(); onSaved(); }} />
      </div>
    </ModalShell>, document.body);
}
