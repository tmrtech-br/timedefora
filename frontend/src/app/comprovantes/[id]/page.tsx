'use client';
import Link from 'next/link';
import { useParams } from 'next/navigation';
import {
  Barcode, CalendarClock, Calendar, CircleCheck, Clock, Gamepad2, Hash, Landmark, LoaderCircle, Lock, Scale,
  Send, ShoppingCart, Ticket, TriangleAlert, Undo2, Wallet, Zap,
} from 'lucide-react';
import RequireAuth from '@/components/RequireAuth';
import DataRows, { type Tone } from '@/components/DataRows';
import { Alert, ErrorBox, PageHeader, Skeleton } from '@/components/ui';
import { ApiError } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { dateTime, moneyWithCents } from '@/lib/format';
import { dayOnly, methodName, providerName, receiptParts, refundState, type ReceiptPart, type RefundReceipt } from '@/lib/refunds';

const PART_STYLE: Record<ReceiptPart['key'], { icon: typeof Undo2; tone?: Tone }> = {
  back: { icon: Undo2, tone: 'back' }, paid: { icon: Wallet }, earlier: { icon: Undo2 }, used: { icon: Clock },
  kept: { icon: Lock, tone: 'kept' }, unrefunded: { icon: Lock },
};

function Comprovante() {
  const { id } = useParams<{ id: string }>();
  const { data: r, error, reload } = useApi<RefundReceipt>(`/me/refunds/${id}`);
  if (error && !r) {
    if (!(error instanceof ApiError) || error.status !== 404) return <ErrorBox error={error} onRetry={reload} />;
    return <>
      <PageHeader title="Comprovante indisponível" subtitle="Não encontramos este comprovante. Ele pode ainda não estar disponível." />
      <div className="row"><Link className="btn primary" href="/pagamentos">Ver pagamentos</Link><Link className="btn" href="/suporte">Abrir chamado</Link></div>
    </>;
  }
  if (!r) return <Skeleton h={320} />;
  const state = refundState(r);
  const done = r.status === 'completed';
  const pending = r.status === 'requested' || r.status === 'processing';
  const amount = moneyWithCents(r.amount_cents);
  const provider = providerName(r.provider, r.provider_environment);
  return <>
    <PageHeader title={done ? 'Comprovante de reembolso' : r.status === 'failed' ? 'Devolução não concluída' : r.overdue ? 'Devolução atrasada' : 'Devolução em andamento'}
      subtitle={`${r.game_title} · reserva ${r.reservation_code}`}>
      <span className={`pill ${state.pill}`}>{state.label}</span>
    </PageHeader>
    <div className="stack" style={{ maxWidth: 640 }}>
      {pending && (r.overdue
        ? <Alert inline kind="warn">O prazo de 5 dias úteis passou e a devolução de <b>{amount}</b> ainda não foi confirmada. <b>Abra um chamado:</b> a equipe resolve com você. Não é preciso pagar nem enviar senha.</Alert>
        : <Alert inline kind="info">Sua devolução de <b>{amount}</b> está em andamento e pode levar <b>até 5 dias úteis</b>. Você não precisa fazer nada; avisamos quando concluir.</Alert>)}
      {r.status === 'failed' && <Alert inline kind="warn">A devolução de <b>{amount}</b> não foi concluída pelo intermediador. <b>Abra um chamado</b> para a equipe resolver.</Alert>}
      <section className="card">
        {done ? <DataRows rows={[
          ...receiptParts(r).map((part) => ({ ...PART_STYLE[part.key], label: part.label, value: moneyWithCents(part.cents) })),
          { icon: Scale, label: 'Regra aplicada', hint: r.rule },
          { icon: Hash, label: 'Protocolo', value: r.protocol },
          { icon: Ticket, label: 'Reserva', value: r.reservation_code },
          { icon: Gamepad2, label: 'Jogo', value: r.game_title },
          { icon: Calendar, label: 'Horário reservado', value: dateTime(r.starts_at) },
          r.purchased_at && { icon: ShoppingCart, label: 'Compra', value: dateTime(r.purchased_at) },
          { icon: Send, label: 'Pedido de devolução', value: dateTime(r.requested_at) },
          r.completed_at && { icon: CircleCheck, label: 'Devolução concluída', value: dateTime(r.completed_at) },
          { icon: Zap, label: 'Meio', value: methodName(r.method) },
          { icon: Landmark, label: 'Intermediador', value: provider },
          r.provider_refund_id && { icon: Barcode, label: 'Código do estorno', value: r.provider_refund_id },
        ]} /> : <DataRows rows={[
          { icon: CircleCheck, label: r.kind === 'cancellation' ? 'Cancelamento confirmado' : 'Devolução registrada', value: dateTime(r.requested_at), tone: 'done' },
          r.status === 'processing' && { icon: Send, label: `Devolução pedida ao ${providerName(r.provider, 'live')}`, value: dateTime(r.requested_at), tone: 'done' },
          r.status === 'failed' ? { icon: TriangleAlert, label: 'Recusada pelo intermediador', value: 'Fale com o suporte', tone: 'kept' }
            : r.overdue ? { icon: TriangleAlert, label: 'Sem confirmação do banco', value: 'Equipe conferindo', tone: 'kept' }
              : { icon: LoaderCircle, label: r.status === 'processing' ? 'Banco processando' : 'Aguardando envio', value: 'Aguardando confirmação', tone: 'now' },
          pending && { icon: CalendarClock, label: 'Prazo (5 dias úteis)', value: `até ${dayOnly(r.deadline_on)}` },
          { icon: Undo2, label: 'Valor a receber', value: amount, tone: 'back' },
          { icon: Hash, label: 'Protocolo', value: r.protocol },
          { icon: Zap, label: 'Meio', value: methodName(r.method) },
          { icon: Landmark, label: 'Intermediador', value: provider },
        ]} />}
        {done && !!r.retained_cents && r.kind === 'cancellation' &&
          <p className="small muted" style={{ marginBottom: 0 }}>Os {moneyWithCents(r.retained_cents)} retidos não são devolvidos depois. Nenhuma taxa foi descontada do valor devolvido.</p>}
      </section>
      <div className="row no-print">
        {done && <button type="button" className="btn primary" onClick={() => window.print()}>Salvar ou imprimir</button>}
        <Link className={`btn${!done && r.overdue ? ' primary' : ''}`} href="/suporte">Abrir chamado</Link>
        <Link className="btn" href="/pagamentos">Voltar para pagamentos</Link>
      </div>
    </div>
  </>;
}

export default function Page() {
  return <RequireAuth><Comprovante /></RequireAuth>;
}
