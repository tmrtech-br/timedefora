'use client';
import { useState } from 'react';
import { ListOrdered } from 'lucide-react';
import { ModalShell } from '@/components/ui';
import QueueList from '@/components/QueueList';
import type { QueueItem } from '@/lib/types';

const PAGE = 50;

/** Botão "Ver fila" que abre a fila do console numa mini tela com rolagem interna e carregamento em partes. Só aparece se houver fila. */
export default function QueueModalButton({ consoleName, items }: { consoleName: string; items: QueueItem[] }) {
  const [open, setOpen] = useState(false);
  const [limit, setLimit] = useState(PAGE);
  if (!items.length) return null;
  const mePos = items.find((q) => q.is_me)?.position ?? 0;
  const shown = Math.max(limit, mePos);
  const rest = items.length - shown;
  return (
    <>
      <button type="button" className="btn sm" aria-haspopup="dialog" onClick={() => { setLimit(PAGE); setOpen(true); }}>
        <ListOrdered size={14} aria-hidden /> Ver fila
      </button>
      {open && (
        <ModalShell title={`Fila · ${consoleName}`} onClose={() => setOpen(false)} allowEscape closeLabel="Fechar">
          <div className="stack">
            <p className="small muted" style={{ margin: 0 }}>{items.length} {items.length === 1 ? 'pessoa' : 'pessoas'} na fila. Só aparecem apelidos e horários estimados.</p>
            <QueueList items={items.slice(0, shown)} maxVisible={8} />
            {rest > 0 && <button type="button" className="btn sm" onClick={() => setLimit(shown + PAGE)}>Mostrar mais ({rest} restantes)</button>}
          </div>
        </ModalShell>
      )}
    </>
  );
}
