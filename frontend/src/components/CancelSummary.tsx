import { Lock, Undo2, Wallet } from 'lucide-react';
import DataRows from '@/components/DataRows';
import { Alert } from '@/components/ui';
import { moneyWithCents } from '@/lib/format';
import type { RefundQuote } from '@/lib/refunds';

type Quoted = { refund_quote?: RefundQuote; total_cents?: number };

/** Valores dos três quadros. Nada é calculado pela regra aqui: vêm da cotação do servidor. */
export function cancelAmounts(r: Quoted) {
  const quote = r.refund_quote;
  if (!quote || quote.band === 'review') return null;
  const paid = quote.automatic ? quote.refund_cents + quote.retained_cents : r.total_cents ?? 0;
  if (!paid) return null;
  return { paid, back: quote.refund_cents, kept: paid - quote.refund_cents };
}

export default function CancelSummary({ reservation }: { reservation: Quoted }) {
  const amounts = cancelAmounts(reservation);
  return <>
    {amounts && <DataRows label="Valores do cancelamento" rows={[
      { icon: Wallet, label: 'Você pagou', value: moneyWithCents(amounts.paid) },
      { icon: Undo2, label: 'Volta para você', value: moneyWithCents(amounts.back), tone: 'back' },
      { icon: Lock, label: 'Fica retido', value: moneyWithCents(amounts.kept), tone: amounts.kept ? 'kept' : undefined },
    ]} />}
    <Alert inline kind="warn"><b>Se você esquecer ou não aparecer no horário, o dinheiro não volta.</b> Se não for jogar, cancele antes do horário começar.</Alert>
  </>;
}
