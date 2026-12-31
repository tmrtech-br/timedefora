'use client';
import Link from 'next/link';
import { Calendar, Gamepad2, Hash, Undo2 } from 'lucide-react';
import DataRows from '@/components/DataRows';
import { useApi } from '@/lib/hooks';
import { dateTime, moneyWithCents } from '@/lib/format';
import { refundState, type RefundReceipt } from '@/lib/refunds';

/** Comprovantes do jogador. Some sem devolução ou enquanto a API ainda não tem a rota. */
export default function RefundList({ reservationId }: { reservationId?: string }) {
  const { data } = useApi<RefundReceipt[]>(reservationId ? `/me/refunds?reservation_id=${reservationId}` : '/me/refunds');
  if (!Array.isArray(data) || !data.length) return null;
  return <section className="stack" aria-label="Comprovantes de reembolso" style={{ maxWidth: 640 }}>
    <h2 style={{ margin: 0 }}>Reembolsos</h2>
    {data.map((r) => {
      const state = refundState(r);
      return <article className="card stack" key={r.id}>
        <DataRows rows={[
          { icon: Undo2, label: 'Volta para você', value: moneyWithCents(r.amount_cents), tone: 'back' },
          { icon: Gamepad2, label: 'Jogo', value: r.game_title },
          { icon: Calendar, label: 'Pedido em', value: dateTime(r.requested_at) },
          { icon: Hash, label: 'Protocolo', value: r.protocol },
        ]} />
        <div className="row" style={{ justifyContent: 'space-between' }}>
          <span className={`pill ${state.pill}`}>{state.label}</span>
          <Link className="btn sm" href={`/comprovantes/${r.id}`}>{r.status === 'completed' ? 'Ver comprovante' : 'Acompanhar devolução'}</Link>
        </div>
      </article>;
    })}
  </section>;
}
