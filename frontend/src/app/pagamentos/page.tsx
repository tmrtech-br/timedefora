'use client';
import Link from 'next/link';
import { useEffect, useState, type FormEvent } from 'react';
import RequireAuth from '@/components/RequireAuth';
import { BlockError, Empty, PageHeader, Skeleton, StatusPill } from '@/components/ui';
import { useApi } from '@/lib/hooks';
import DateFilter from '@/components/DateFilter';
import RefundList from '@/components/RefundList';
import { dateTime, moneyWithCents, PAYMENT_STATUS } from '@/lib/format';
import styles from './payments.module.css';
import table from '@/components/ResponsiveTable.module.css';

type Payment = { id: string; status: string; method: string | null; provider: string; provider_environment?: string | null; amount_cents: number; created_at: string; reservation_code: string; game_title: string; refunded_cents: number };
const METHODS: Record<string, string> = { pix: 'Pix', card: 'Cartão', unknown: 'Não informado' };
const INITIAL = { q: '', method: '', status: '', date_from: '', date_to: '' };

function Pagamentos() {
  const [filters, setFilters] = useState(INITIAL);
  const [search, setSearch] = useState('');
  const [moreFilters, setMoreFilters] = useState(false);
  // Como no catálogo, o filtro vale assim que muda; só o texto espera a pessoa parar de digitar.
  useEffect(() => { const timer = setTimeout(() => setSearch(filters.q), 300); return () => clearTimeout(timer); }, [filters.q]);
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries({ ...filters, q: search })) {
    if (value.trim()) params.set(key, value.trim());
  }
  const query = params.toString();
  const extraCount = Array.from(params.keys()).filter((key) => key !== 'q').length;
  const { data, error, loading, reload } = useApi<Payment[]>(query ? `/me/payments?${query}` : '/me/payments');
  // O selo some quando "Pagamentos reais" é ligado. Sem resposta do servidor ele fica: não passa teste por cobrança real.
  const testMode = useApi<{ payments_simulated: boolean }>('/health').data?.payments_simulated !== false;

  const clear = () => { setFilters(INITIAL); setSearch(''); };

  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSearch(filters.q);
  }

  return (
    <>
      <PageHeader title="Pagamentos" subtitle="Histórico de compras e reembolsos." />
      <form className={styles.filters} onSubmit={apply}>
        <label className="field">Reserva ou jogo
          <input type="search" maxLength={120} placeholder="Código da reserva ou nome do jogo" value={filters.q} onChange={(e) => setFilters({ ...filters, q: e.target.value })} />
        </label>
        <div id="payment-more-filters" className={styles.extra} data-open={moreFilters}>
        <label className="field">Meio de pagamento
          <select value={filters.method} onChange={(e) => setFilters({ ...filters, method: e.target.value })}>
            <option value="">Todos</option>
            {Object.entries(METHODS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        <label className="field">Status
          <select value={filters.status} onChange={(e) => setFilters({ ...filters, status: e.target.value })}>
            <option value="">Todos</option>
            {Object.entries(PAYMENT_STATUS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        <DateFilter label="Data inicial" max={filters.date_to} value={filters.date_from} onChange={(value) => setFilters({ ...filters, date_from: value })} />
        <DateFilter label="Data final" min={filters.date_from} value={filters.date_to} onChange={(value) => setFilters({ ...filters, date_to: value })} />
        </div>
        <div className="row">
          <button type="button" className={`btn ${styles.toggle}`} aria-expanded={moreFilters} aria-controls="payment-more-filters" onClick={() => setMoreFilters(!moreFilters)}>
            {moreFilters ? 'Menos filtros' : extraCount ? `Mais filtros (${extraCount})` : 'Mais filtros'}</button>
          <button className="btn" type="button" disabled={!query && !Object.values(filters).some(Boolean)} onClick={clear}>Limpar filtros</button>
        </div>
      </form>

      <BlockError what="os pagamentos" error={error} onRetry={reload} />
      {loading ? <Skeleton h={160} /> : !error && (data?.length ? (
        <div key={query} className={`card table-wrap max10 ${styles.scroll} ${table.cards}`} tabIndex={0} role="region" aria-label="Tabela de pagamentos">
          <table className="table" role="table">
            <thead><tr><th>Data</th><th>Reserva</th><th>Meio</th><th>Valor</th><th>Reembolsado</th><th>Status</th></tr></thead>
            <tbody>{data.map((payment) => (
              <tr key={payment.id} role="row">
                <td role="cell" data-label="Data">{dateTime(payment.created_at)}</td>
                <td role="cell" data-label="Reserva">{payment.reservation_code} · {payment.game_title}</td>
                <td role="cell" data-label="Meio"><div className={styles.method}>
                  <span>{METHODS[payment.method ?? 'unknown'] || METHODS.unknown}</span>
                  {payment.provider === 'simulated' && testMode && <span className="pill amber">simulado</span>}
                  {/* Cobrança de teste num intermediador segue marcada mesmo depois de ligar o real. */}
                  {(payment.provider_environment === 'test' || (payment.provider === 'stripe' && !payment.provider_environment))
                    && <span className="pill amber">teste</span>}
                </div></td>
                <td role="cell" data-label="Valor">{moneyWithCents(payment.amount_cents)}</td>
                <td role="cell" data-label="Reembolsado">{payment.refunded_cents ? moneyWithCents(payment.refunded_cents) : '—'}</td>
                <td role="cell" data-label="Status"><StatusPill status={payment.status} map={PAYMENT_STATUS} /></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      ) : <Empty>{query
        ? <><p>Nenhum pagamento encontrado para esses filtros.</p><button type="button" className="btn" onClick={clear}>Limpar filtros</button></>
        : <><p>Nenhum pagamento.</p><Link className="btn primary" href="/jogos">Ver jogos</Link></>}</Empty>)}
      <RefundList />
    </>
  );
}

export default function Page() {
  return <RequireAuth><Pagamentos /></RequireAuth>;
}
