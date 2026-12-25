'use client';
import { BusyControl } from '@/components/busy/Busy';
import { useActing } from '@/components/busy/useActing';
import { patch } from '@/lib/api';
import { TICKET_STATUS } from '@/lib/format';
import { useConfirm } from './common';

/** Card 503 (A11): seletor de status do chamado; "Fechado" só vale depois de confirmar (o cliente não responde mais). */
export default function TicketStatus({ id, subject, status, run, onSaved }: {
  id: string; subject: string; status: string; run: (action: () => Promise<void>) => unknown; onSaved: () => unknown;
}) {
  const [confirm, dialog] = useConfirm();
  const { isActing, act } = useActing();
  async function change(next: string) {
    if (next === 'closed' && !await confirm({ title: 'Fechar este chamado?', message: `"${subject}": depois de fechado o cliente não consegue mais responder.`, confirm: 'Fechar chamado', danger: true })) return;
    await act(id, async () => { await run(async () => { await patch(`/admin/support/tickets/${id}`, { status: next }); await onSaved(); }); });
  }
  return <>
    <BusyControl busy={isActing(id)} label="Salvando…">{(working) => <select className="btn sm" aria-label={`Status do chamado ${subject}`} value={status} disabled={working} onChange={(e) => void change(e.target.value)}>
      {Object.entries(TICKET_STATUS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
    </select>}</BusyControl>
    {dialog}
  </>;
}
