import { Lock, Undo2, Wallet } from 'lucide-react';
import DataRows from '@/components/DataRows';
import { Alert } from '@/components/ui';
import { moneyWithCents } from '@/lib/format';
import { cancelAmounts, type RefundQuote } from '@/lib/refunds';

type Quoted = { refund_quote?: RefundQuote };

export default function CancelSummary({ reservation }: { reservation: Quoted }) {
  const amounts = cancelAmounts(reservation);
  return <>
    {amounts && <DataRows label="Valores do cancelamento" rows={[
      { icon: Wallet, label: 'Você pagou', value: moneyWithCents(amounts.paid) },
      { icon: Undo2, label: 'Volta para você', value: moneyWithCents(amounts.back), tone: 'back' },
      { icon: Lock, label: 'Fica retido', value: moneyWithCents(amounts.kept), tone: amounts.kept ? 'kept' : undefined },
    ]} />}
    {reservation.refund_quote?.retry_obligation_id && <Alert inline kind="info">Ao confirmar, será retomado o reembolso anteriormente recusado desta reserva.</Alert>}
    {reservation.refund_quote?.band !== 'review' && <Alert inline kind="warn"><b>Se você esquecer ou não aparecer no horário, o dinheiro não volta.</b> Se não for jogar, cancele antes do horário começar.</Alert>}
  </>;
}
