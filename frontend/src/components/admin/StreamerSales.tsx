'use client';
import { useState } from 'react';
import { BarChart3, Info, Percent, Ticket, TrendingUp, Wallet } from 'lucide-react';
import DateFilter from '@/components/DateFilter';
import { Alert, Field } from '@/components/ui';
import { useApi } from '@/lib/hooks';
import { moneyWithCents as money } from '@/lib/format';
import { type Origin, useOrigin } from '@/lib/useOrigin';
import { useSeesMoney } from '@/lib/useSeesMoney';
import { BarList, KpiCard, SERIES, VizCard } from './charts';
import { DataTable, type GridSort } from './common';
import styles from './StreamerSales.module.css';

type Sums = {
  sales_count: number; net_paid_cents: number; commission_cents: number; commission_paid_cents: number; commission_due_cents: number;
  commission_held_cents: number; commission_forecast_cents: number; owner_share_cents: number; profit_cents: number;
};
type Item = Sums & { streamer_id: string; name: string; status: string; commission_bps: number; coupon_code: string };
type Summary = { formula: string; note: string; items: Item[]; totals: Sums & { streamers_count: number; refunded_count: number } };
type Row = Item & { id: string; rank: number };
type Metric = 'net_paid_cents' | 'sales_count' | 'commission_cents';

const PRESETS = [['7', '7 dias'], ['30', '30 dias'], ['90', '90 dias'], ['month', 'Mês'], ['custom', 'Personalizado']] as const;
type Preset = (typeof PRESETS)[number][0];
const METRICS: Record<Metric, [string, string, string]> = {
  net_paid_cents: ['Valor pago', 'Valor líquido pago pelos clientes', SERIES[0]],
  sales_count: ['Qtd.', 'Quantidade de reservas pagas com cupom', SERIES[3]],
  commission_cents: ['Comissão', 'Comissão do streamer no período', SERIES[2]],
};

const shift = (iso: string, days: number) => new Date(Date.parse(iso + 'T12:00:00Z') + days * 864e5).toISOString().slice(0, 10);
const br = (iso: string) => iso.split('-').reverse().join('/');
const share = (part: number, whole: number) => whole ? `${(part / whole * 100).toLocaleString('pt-BR', { maximumFractionDigits: 1 })}%` : '0%';
const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
const bps = (value: number) => `${(value / 100).toLocaleString('pt-BR')}%`;

function commissionSplit(s: Sums) {
  return [`Paga ${money(s.commission_paid_cents)}`, `Devida ${money(s.commission_due_cents + s.commission_held_cents)}`,
    ...(s.commission_forecast_cents ? [`Prevista ${money(s.commission_forecast_cents)}`] : [])].join(' · ');
}

/** Card 603: desempenho e lucro por streamer no período. Só leitura; fica em Financeiro > Streamers. */
export default function StreamerSales() {
  const seesMoney = useSeesMoney();
  const today = new Date(Date.now() - 3 * 3600e3).toISOString().slice(0, 10);
  const [preset, setPreset] = useState<Preset>('30');
  const [custom, setCustom] = useState({ from: shift(today, -29), to: today });
  const { view, setView } = useOrigin();
  const [metric, setMetric] = useState<Metric>('net_paid_cents');
  const [showFormula, setShowFormula] = useState(true);
  const [sort, setSort] = useState<GridSort>({ key: seesMoney ? 'profit_cents' : 'sales_count', direction: 'desc' });

  const { from, to } = preset === 'custom' ? custom
    : { from: preset === 'month' ? today.slice(0, 8) + '01' : shift(today, 1 - Number(preset)), to: today };
  const rangeError = !from || !to ? 'Informe as duas datas.' : from > to ? 'A data inicial não pode ser maior que a data final.' : '';
  const report = useApi<Summary>(rangeError || !view ? null : `/admin/streamers/sales-summary?${new URLSearchParams({
    date_from: new Date(`${from}T00:00:00-03:00`).toISOString(), date_to: new Date(`${to}T23:59:59.999-03:00`).toISOString(), view })}`);
  const data = report.data;
  const t = data?.totals;
  const chosen: Metric = seesMoney ? metric : 'sales_count';

  const ordered = [...(data?.items ?? [])].sort((a, b) => {
    const by = sort.key === 'name' ? a.name.localeCompare(b.name, 'pt-BR')
      : Number(a[sort.key as keyof Sums]) - Number(b[sort.key as keyof Sums]);
    return sort.direction === 'asc' ? by : -by;
  });
  // Sem o financeiro, quem só tem venda estornada não tem o que mostrar.
  const rows: Row[] = ordered.filter((item) => seesMoney || item.sales_count > 0).map((item, i) => ({ ...item, id: item.streamer_id, rank: i + 1 }));
  const top = (key: keyof Sums) => Math.max(1, ...rows.map((r) => r[key]));
  const bar = (value: number, max: number, color: string) => <div className="viz-bar-track" aria-hidden>
    <span style={{ width: `${Math.max(0, value / max * 100)}%`, background: color }} /></div>;
  const onSort = Object.assign((next: GridSort) => setSort(next), { server: true });

  const cols: [string, (r: Row) => React.ReactNode, string][] = [
    ['Streamer', (r) => <div className={styles.who}><i className={styles.rank}>{r.rank}</i><div><strong>{r.name}</strong>
      <small>{r.coupon_code}{seesMoney && ` · ${bps(r.commission_bps)}`}{r.status === 'paused' && ' · Pausado'}</small></div></div>, 'name'],
    ['Vendas', (r) => <div className={styles.num}><strong>{r.sales_count}</strong><small className={styles.nowrap}>{share(r.sales_count, t!.sales_count)} do total</small></div>, 'sales_count'],
  ];
  if (seesMoney) cols.push(
    ['Valor pago', (r) => <div className={styles.num}><strong>{money(r.net_paid_cents)}</strong>{bar(r.net_paid_cents, top('net_paid_cents'), SERIES[0])}</div>, 'net_paid_cents'],
    ['Comissão streamer', (r) => <div className={styles.num}><strong>{money(r.commission_cents)}</strong><small>{commissionSplit(r)}</small>
      {r.commission_held_cents > 0 && <small className={styles.held}>{money(r.commission_held_cents)} em análise</small>}</div>, 'commission_cents'],
    ['Proprietário', (r) => <div className={styles.num}><strong>{money(r.owner_share_cents)}</strong></div>, 'owner_share_cents'],
    ['Lucro Time de Fora', (r) => <div className={`${styles.num} ${r.profit_cents < 0 ? styles.loss : styles.profit}`}><strong>{money(r.profit_cents)}</strong>
      <small>{share(r.profit_cents, r.net_paid_cents)} do pago</small>{bar(r.profit_cents, top('profit_cents'), SERIES[1])}</div>, 'profit_cents'],
  );

  return <VizCard title="Desempenho e lucro por streamer" icon={BarChart3}
    subtitle={`${br(from)} a ${br(to)} · ${view === 'test' ? 'Teste e simulação' : 'Pagamentos reais'} · horário de Brasília`}
    action={seesMoney ? <button type="button" className="btn sm" aria-expanded={showFormula} onClick={() => setShowFormula((v) => !v)}>
      <Info size={14} aria-hidden /> Fórmula do lucro</button> : undefined}>
    <div className="viz-filterbar">
      <Field label="Origem dos dados"><select value={view ?? 'real'} onChange={(e) => setView(e.target.value as Origin)}>
        <option value="real">Pagamentos reais</option><option value="test">Teste e simulação</option></select></Field>
      <div className={`viz-segment ${styles.presets}`} role="group" aria-label="Período">
        {PRESETS.map(([value, label]) => <button key={value} type="button" aria-pressed={preset === value} onClick={() => setPreset(value)}>{label}</button>)}
      </div>
      {preset === 'custom' && <>
        <DateFilter label="Data inicial" max={custom.to || today} value={custom.from} onChange={(value) => setCustom((c) => ({ ...c, from: value }))} />
        <DateFilter label="Data final" min={custom.from || undefined} max={today} value={custom.to} onChange={(value) => setCustom((c) => ({ ...c, to: value }))} />
      </>}
    </div>
    {view === 'test' && <p className="small"><span className="pill amber">TESTE</span> Dados de teste e simulação, separados dos pagamentos reais.</p>}
    {seesMoney && showFormula && data && <div className={styles.formula}>
      <p><strong>{data.formula}</strong></p><p>{data.note}</p></div>}

    {rangeError ? <Alert inline kind="warn">{rangeError}</Alert>
      : report.error ? <Alert inline kind="error">{report.error.message} <button type="button" className="btn sm" onClick={() => { void report.reload(); }}>Tentar de novo</button></Alert>
      : !data || !t ? <div className="skeleton" role="status" aria-label="Carregando desempenho" style={{ height: 180 }} />
      : !data.items.length ? <div className="empty" role="status"><strong>Nenhuma venda com cupom de streamer no período selecionado.</strong>
        <p className="small">Amplie o período ou troque a origem dos dados entre pagamentos reais e teste.</p></div>
      : <>
        <div className={`viz-kpis ${styles.kpis}`}>
          <KpiCard label="Vendas com cupom" value={String(t.sales_count)} icon={Ticket} tone={SERIES[3]} 
            hint={[plural(t.streamers_count, 'streamer com venda', 'streamers com venda'),
              ...(t.refunded_count ? [plural(t.refunded_count, 'estornada fora da conta', 'estornadas fora da conta')] : [])].join(' · ')} />
          {seesMoney && <>
            <KpiCard index={1} label="Pago pelos clientes" value={money(t.net_paid_cents)} icon={Wallet} hint={`Ticket médio ${money(t.sales_count ? Math.round(t.net_paid_cents / t.sales_count) : 0)}`} />
            <KpiCard index={2} label="Comissão streamers" value={money(t.commission_cents)} icon={Percent} tone={SERIES[2]} hint={commissionSplit(t)} />
            <KpiCard index={3} label="Lucro Time de Fora" value={money(t.profit_cents)} icon={TrendingUp} tone={SERIES[1]} hint={`${share(t.profit_cents, t.net_paid_cents)} do valor pago`} />
          </>}
        </div>

        <div className={styles.pair}>
          {seesMoney && <section className={styles.panel} aria-label="Lucro para o Time de Fora">
            <header><h3>Lucro para o Time de Fora</h3><p>Valor pago menos comissão e parte do proprietário</p></header>
            <BarList visible={5} color={SERIES[1]} format={money} rows={data.items.map((i) => ({ label: i.name, value: i.profit_cents,
              note: `${plural(i.sales_count, 'venda', 'vendas')} · pago ${money(i.net_paid_cents)}` }))} />
          </section>}
          <section className={styles.panel} aria-label="Quem vendeu mais">
            <header><h3>Quem vendeu mais</h3><p>{METRICS[chosen][1]}</p>
              {seesMoney && <div className="viz-segment" role="group" aria-label="Medida">
                {(Object.keys(METRICS) as Metric[]).map((key) => <button key={key} type="button" aria-pressed={metric === key} onClick={() => setMetric(key)}>{METRICS[key][0]}</button>)}
              </div>}
            </header>
            <BarList key={chosen} visible={5} color={METRICS[chosen][2]} format={chosen === 'sales_count' ? (v) => plural(v, 'venda', 'vendas') : money}
              rows={data.items.filter((i) => chosen !== 'sales_count' || i.sales_count > 0).map((i) => ({ label: i.name, value: i[chosen], note: `cupom ${i.coupon_code}${seesMoney ? ` · comissão ${bps(i.commission_bps)}` : ''}` }))} />
          </section>
        </div>

        <section className={styles.panel} aria-label="Ranking por streamer">
          <header><h3>Ranking por streamer</h3><p>{plural(t.streamers_count, 'streamer com venda', 'streamers com venda')} no período</p></header>
          <div className={styles.table}><DataTable limit={5} rows={rows} cols={cols} sort={sort} onSort={onSort} /></div>
        </section>
      </>}
  </VizCard>;
}
