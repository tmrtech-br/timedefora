export type RefundReceipt = {
  id: string; protocol: string; status: 'requested' | 'processing' | 'completed' | 'failed';
  kind: 'cancellation' | 'platform_failure' | 'other'; rule: string;
  amount_cents: number; paid_cents: number; retained_cents: number;
  earlier_cents: number; used_cents: number; unrefunded_cents: number;
  minutes_total: number | null; minutes_used: number | null;
  reservation_code: string; game_title: string; starts_at: string;
  purchased_at: string | null; requested_at: string; completed_at: string | null;
  method: string | null; provider: string; provider_environment: string | null; provider_refund_id: string | null;
  deadline_on: string; overdue: boolean;
};
export type RefundSale = {
  what: string; starts_at: string; sale_cents: number; part_cents: number; platform_cents: number;
  used_cents: number; refund_cents: number; refund_failed_cents: number; refund_pending: boolean; method: string | null; provider: string; provider_environment: string | null;
};

export function providerName(provider: string, environment: string | null) {
  const name = { mercadopago: 'Mercado Pago', stripe: 'Stripe', simulated: 'Simulado' }[provider] ?? provider;
  return environment === 'test' || (provider === 'stripe' && !environment) ? `${name} (em ambiente de teste)` : name;
}

export function methodName(method: string | null) {
  return method === 'pix' ? 'Pix, para a mesma conta que pagou' : method === 'card' ? 'Cartão usado na compra' : 'Mesmo meio da compra';
}

export function refundState(receipt: Pick<RefundReceipt, 'status' | 'overdue'>): { label: string; pill: string } {
  if (receipt.status === 'completed') return { label: 'Concluído', pill: 'green' };
  if (receipt.status === 'failed') return { label: 'Não concluído', pill: 'red' };
  return receipt.overdue ? { label: 'Passou do prazo', pill: 'amber' } : { label: 'Em andamento', pill: 'cyan' };
}

/** 'AAAA-MM-DD' do servidor, sem converter para o fuso do navegador. */
export function dayOnly(value: string) {
  return value.split('-').reverse().join('/');
}

export type RefundQuote = { retry_obligation_id?: string | null; band?: string; automatic: boolean; refund_cents: number; retained_cents: number; message: string };

/**
 * Valores dos três quadros do cancelamento, só quando o servidor já decidiu a devolução.
 * Na análise da equipe não há quadro: parte do pago pode já ter sido devolvida.
 */
export function cancelAmounts(r: { refund_quote?: RefundQuote }) {
  const quote = r.refund_quote;
  if (!quote?.automatic) return null;
  const paid = quote.refund_cents + quote.retained_cents;
  return paid ? { paid, back: quote.refund_cents, kept: quote.retained_cents } : null;
}

export type ReceiptPart = { key: 'back' | 'paid' | 'earlier' | 'used' | 'kept' | 'unrefunded'; label: string; cents: number };

/** Linhas de dinheiro do comprovante concluído: fora "Você pagou", elas somam o valor pago. */
export function receiptParts(r: RefundReceipt): ReceiptPart[] {
  const earlier = r.earlier_cents ?? 0;
  const used = r.used_cents ?? 0;
  const kept = r.retained_cents ?? 0;
  const unrefunded = r.unrefunded_cents ?? 0;
  const parts: (ReceiptPart | false)[] = [
    { key: 'back', label: 'Volta para você', cents: r.amount_cents },
    { key: 'paid', label: 'Você pagou', cents: r.paid_cents },
    earlier > 0 && { key: 'earlier', label: 'Já devolvido antes', cents: earlier },
    used > 0 && { key: 'used', label: 'Tempo jogado', cents: used },
    (kept > 0 || (r.kind === 'cancellation' && !used && !unrefunded)) && { key: 'kept', label: 'Fica retido', cents: kept },
    unrefunded > 0 && { key: 'unrefunded', label: 'Não incluído nesta devolução', cents: unrefunded },
  ];
  return parts.filter((part): part is ReceiptPart => Boolean(part));
}
