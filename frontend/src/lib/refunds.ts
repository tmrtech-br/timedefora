export type RefundReceipt = {
  id: string; protocol: string; status: 'requested' | 'processing' | 'completed' | 'failed';
  kind: 'cancellation' | 'platform_failure' | 'other'; rule: string;
  amount_cents: number; paid_cents: number; retained_cents: number | null;
  minutes_total: number | null; minutes_used: number | null;
  reservation_code: string; game_title: string; starts_at: string;
  purchased_at: string | null; requested_at: string; completed_at: string | null;
  method: string | null; provider: string; provider_environment: string | null; provider_refund_id: string | null;
  deadline_on: string; overdue: boolean;
};
export type RefundSale = {
  what: string; starts_at: string; sale_cents: number; part_cents: number; platform_cents: number;
  refund_cents: number; refund_pending: boolean; method: string | null; provider: string; provider_environment: string | null;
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

export type RefundQuote = { band?: string; automatic: boolean; refund_cents: number; retained_cents: number; message: string };
