'use client';
import { createPortal } from 'react-dom';
import { PayoutForm } from '@/components/owner/PayoutForm';
import { toast } from '@/components/Toaster';
import { ModalShell } from '@/components/ui';
import styles from './PixDialog.module.css';

/** Chave Pix numa janela por cima do cadastro do console, que não perde a etapa. */
export default function PixDialog({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  return createPortal(
    <ModalShell title="Cadastrar chave Pix" onClose={onClose} allowEscape className={styles.window}>
      <div className="stack">
        <p className="small muted">Os repasses são feitos apenas por Pix. A chave precisa estar em seu nome.</p>
        <PayoutForm onSaved={() => { toast('ok', 'Chave Pix salva.'); onClose(); onSaved(); }} />
      </div>
    </ModalShell>, document.body);
}
