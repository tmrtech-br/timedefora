'use client';
import { Landmark } from 'lucide-react';
import { useAuth } from '@/lib/auth';
import { moneyWithCents as money } from '@/lib/format';
import { useApi } from '@/lib/hooks';

export type StripeBalance = {
  status: 'ok' | 'unavailable';
  mode: 'test';
  payments_live: boolean;
  currency: 'BRL';
  available_cents: number | null;
  pending_cents: number | null;
  connect_reserved_cents: number | null;
  cached: boolean;
  checked_at: string;
};

/** Card 687: linha somente leitura de saldo Stripe (teste) na Visão geral. Somente superadmin. */
export function StripeBalanceRow() {
  const { me } = useAuth();
  const isSuper = Boolean(me?.roles.includes('superadmin'));
  const { data, error, loading } = useApi<StripeBalance>(isSuper ? '/admin/stripe-balance' : null, 60_000);
  if (!isSuper) return null;

  const isTest = !data || data.payments_live !== true || data.mode === 'test';
  const ready = Boolean(data && !error && data.status === 'ok' && data.available_cents != null && data.pending_cents != null);

  return (
    <section className="viz-stripe-balance" aria-label={isTest ? 'Saldo Stripe (teste)' : 'Saldo Stripe'}>
      <div className="viz-stripe-balance-head">
        <span className="viz-stripe-balance-icon"><Landmark size={16} aria-hidden /></span>
        <strong>{isTest ? 'Saldo Stripe (teste)' : 'Saldo Stripe'}</strong>
        {isTest && <span className="pill amber">Teste</span>}
        <span className="viz-stripe-balance-note">Somente leitura</span>
      </div>
      <div className="viz-stripe-balance-values">
        {loading && !data && !error ? (
          <span className="viz-stripe-balance-muted" role="status">Consultando saldo…</span>
        ) : ready && data ? (
          <>
            <span className="viz-chip">
              <span>Disponível</span>
              <b>{money(data.available_cents)}</b>
            </span>
            <span className="viz-chip">
              <span>Pendente</span>
              <b>{money(data.pending_cents)}</b>
            </span>
            {data.connect_reserved_cents != null && (
              <span className="viz-chip">
                <span>Reservado para Connect</span>
                <b>{money(data.connect_reserved_cents)}</b>
              </span>
            )}
          </>
        ) : (
          <span className="viz-stripe-balance-muted" role="status">Saldo indisponível no momento</span>
        )}
      </div>
    </section>
  );
}
