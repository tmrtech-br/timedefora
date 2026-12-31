'use client';
import { Calendar, Info, Landmark, Split, Undo2, Wallet, Zap } from 'lucide-react';
import DataRows from '@/components/DataRows';
import { useApi } from '@/lib/hooks';
import { dateTime, moneyWithCents } from '@/lib/format';
import { providerName, type RefundSale } from '@/lib/refunds';

/** Venda com reembolso, do lado de quem recebe. Some sem vendas ou enquanto a API ainda não tem a rota. */
export default function RefundSales({ kind }: { kind: 'owner' | 'streamer' }) {
  const streamer = kind === 'streamer';
  const { data } = useApi<RefundSale[]>(streamer ? '/streamer/refund-sales' : '/owner/refund-sales');
  if (!Array.isArray(data) || !data.length) return null;
  const title = streamer ? 'Reembolsos das suas indicações' : 'Reembolsos dos seus consoles';
  return <section className="stack" aria-label={title} style={{ maxWidth: 640 }}>
    <h3 style={{ margin: 0 }}>{title}</h3>
    <p className="small muted" style={{ margin: 0 }}>Quando o jogador cancela em cima da hora, parte do valor fica retida. Por enquanto esse valor fica com a plataforma; a divisão com proprietários e streamers ainda vai ser ligada e será avisada. O jogador não é identificado aqui.</p>
    {data.map((s, i) => <article className="card" key={`${s.starts_at}-${i}`}>
      <DataRows rows={[
        { icon: Info, label: s.what, tone: 'title' },
        { icon: Calendar, label: 'Sessão', value: dateTime(s.starts_at) },
        { icon: Wallet, label: 'Venda', value: moneyWithCents(s.sale_cents) },
        { icon: Split, label: streamer ? 'Sua comissão' : 'Sua parte', value: moneyWithCents(s.part_cents), tone: 'mine' },
        { icon: Landmark, label: 'Retido pela plataforma', value: moneyWithCents(s.platform_cents), tone: 'kept' },
        { icon: Undo2, label: 'Estorno ao jogador', value: moneyWithCents(s.refund_cents), tone: 'now', hint: s.refund_pending ? 'Em andamento' : undefined },
        s.refund_cents > 0 && { icon: Zap, label: 'Meio do estorno', value: `${s.method === 'card' ? 'Cartão' : 'Pix'} · ${providerName(s.provider, s.provider_environment)}` },
      ]} />
    </article>)}
  </section>;
}
