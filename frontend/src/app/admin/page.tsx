'use client';
import { useAuth } from '@/lib/auth';
import { useState } from 'react';
import {
  Activity, AlarmClock, CircleAlert, Clock3, CreditCard, Gamepad2, ListOrdered, MailWarning, Monitor, MonitorPlay,
  TrendingUp, Users, Wallet, Wrench,
} from 'lucide-react';
import { exportExcel } from '@/components/admin/exportReport';
import { StripeBalanceRow } from '@/components/admin/StripeBalanceRow';
import { TurnBudgetCard } from '@/components/admin/TurnBudgetCard';
import { ExportButtons } from '@/components/admin/AdminHeader';
import { downloadReportPdf } from '@/lib/reportPdf';
import { BarList, compact, Donut, Gauge, KpiCard, moneyAxis, SERIES, STATUS_TONE, TrendChart, VizCard } from '@/components/admin/charts';
import { Empty, ErrorBox, Field, Skeleton } from '@/components/ui';
import { useSeesMoney } from '@/lib/useSeesMoney';
import { useApi } from '@/lib/hooks';
import { type Origin, useOrigin } from '@/lib/useOrigin';
import { dateTime, moneyWithCents as money } from '@/lib/format';
import { BusyButton } from '@/components/busy/Busy';

type Day = { day: string; revenue_cents: number; reservations: number; minutes: number };
type O = { period: string; view: 'real' | 'test' | 'unpaid'; kpis: Record<string, number>; utilization_month: { name: string; minutes: number }[];
  top_games_month: { title: string; reservations: number; revenue_cents: number }[];
  alerts: { id: string; kind: string; description: string; started_at: string }[]; daily?: Day[]; previous_revenue_month?: number };

const K: [string, string, boolean?][] = [['users_total', 'Usuários'], ['users_online', 'Online (15 min)'], ['consoles_total', 'Consoles'], ['consoles_available', 'Disponíveis'],
  ['consoles_busy', 'Ocupados'], ['consoles_maintenance', 'Manutenção'], ['consoles_offline', 'Offline/degradados'], ['sessions_active', 'Sessões ativas'],
  ['queue_waiting', 'Aguardando na fila'], ['revenue_today', 'Receita hoje', true], ['revenue_month', 'Receita no mês', true], ['minutes_sold_month', 'Minutos vendidos (mês)'],
  ['payments_pending', 'Pagamentos pendentes'], ['incidents_open', 'Incidentes abertos'], ['deliveries_failed', 'E-mails com falha'],
  ['reservations_needing_resolution', 'Reservas em resolução'], ['cancellation_requests_open', 'Cancelamentos a analisar']];
const MONTHLY_METRICS = K.filter(([key]) => key === 'revenue_month' || key === 'minutes_sold_month');

const MONTHS = Array.from({ length: 12 }, (_, month) =>
  new Intl.DateTimeFormat('pt-BR', { month: 'long', timeZone: 'UTC' }).format(new Date(Date.UTC(2000, month, 1))));
const number = new Intl.NumberFormat('pt-BR');
const currentPeriod = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'America/Sao_Paulo' }).format(new Date()).slice(0, 7);
const dayLabel = (iso: string) => iso.slice(8, 10) + '/' + iso.slice(5, 7);
const minutesText = (m: number) => m >= 60 ? `${number.format(Math.floor(m / 60))} h ${m % 60 ? `${m % 60} min` : ''}`.trim() : `${number.format(m)} min`;

const INCIDENT: Record<string, string> = {
  console_failure: 'Falha no console', stream_failure: 'Falha na transmissão', agent_offline: 'Agente desconectado',
  platform_delay: 'Atraso na plataforma', other: 'Outro incidente',
};
const incidentName = (kind: string) => INCIDENT[kind] ?? 'Incidente';

export default function Overview() {
  const { me } = useAuth();
  // Card 503 (A2): dinheiro só para quem abre o Financeiro (mesma regra do menu do painel).
  const seesMoney = useSeesMoney();
  const [period, setPeriod] = useState(currentPeriod);
  const { view, setView, openedInTest } = useOrigin();
  const [year, month] = period.split('-');
  const [yearDraft, setYearDraft] = useState(year);
  const [monthDraft, setMonthDraft] = useState(month);
  const [currentYear, currentMonth] = currentPeriod().split('-');
  // Só gira depois de um "Aplicar": o carregamento inicial já tem esqueleto.
  const [asked, setAsked] = useState(false);
  const { data: overview, error, reload, loading } = useApi<O>(view ? `/admin/overview?month=${period}&view=${view}` : null, 15000);
  const data = overview?.period === period && overview.view === view && !error ? overview : null;
  const isCurrentPeriod = period === `${currentYear}-${currentMonth}`;
  const [search, setSearch] = useState('');
  const [kind, setKind] = useState('');
  const [searchDraft, setSearchDraft] = useState('');
  const [kindDraft, setKindDraft] = useState('');
  const [chosenMetric, setMetric] = useState<'revenue' | 'minutes' | 'reservations'>('revenue');
  const metric = !seesMoney && chosenMetric === 'revenue' ? 'minutes' : chosenMetric;
  const query = search.trim().toLocaleLowerCase('pt-BR');
  const consoles = data?.utilization_month.filter((r) => r.name.toLocaleLowerCase('pt-BR').includes(query)) ?? null;
  const games = data?.top_games_month.filter((r) => r.title.toLocaleLowerCase('pt-BR').includes(query)) ?? null;
  const alerts = data?.alerts.filter((r) => (!kind || r.kind === kind) && r.description.toLocaleLowerCase('pt-BR').includes(query)) ?? null;
  const periodLabel = `${MONTHS[Number(month) - 1]} de ${year}`;
  const exportHeader = { title: 'Visão geral da operação', subtitle: `Período dos indicadores mensais: ${periodLabel} · Emitido em ${dateTime(new Date().toISOString())}` };
  const reportData = data ? [
    { title: 'Indicadores', headers: ['Indicador', 'Valor'], rows: (isCurrentPeriod ? K : MONTHLY_METRICS).map(([key, label, currency]) => [label, currency ? money(data.kpis[key]) : data.kpis[key]]) },
    { title: 'Receita por dia', headers: ['Dia', 'Receita', 'Reservas', 'Minutos'], rows: (data.daily ?? []).map((d) => [dayLabel(d.day), money(d.revenue_cents), d.reservations, d.minutes]) },
    { title: 'Utilização por console', headers: ['Console', 'Minutos'], rows: (consoles ?? []).map((r) => [r.name, r.minutes]) },
    { title: 'Jogos', headers: ['Jogo', 'Reservas', 'Receita'], rows: (games ?? []).map((r) => [r.title, r.reservations, money(r.revenue_cents)]) },
    { title: 'Alertas e incidentes', headers: ['Tipo', 'Descrição', 'Desde'], rows: (alerts ?? []).map((r) => [incidentName(r.kind), r.description, dateTime(r.started_at)]) },
  ] : [];
  const noPeriodData = Boolean(data && !data.utilization_month.length && !data.top_games_month.length
    && !data.alerts.length && !MONTHLY_METRICS.some(([key]) => data.kpis[key]));

  // Financeiro e Notificações exigem nível de administrador: sem acesso, fica só a contagem.
  const canOpen = (section: string) => Boolean(me?.roles.some((r) => r === 'admin' || r === 'superadmin'))
    && me?.permission_overrides?.['level:admin'] !== false
    && (Boolean(me?.roles.includes('superadmin')) || me?.permission_overrides?.[`menu:${section}`] !== false);
  const k = data?.kpis ?? {};
  const daily = data?.daily ?? [];
  const prev = data?.previous_revenue_month ?? 0;
  const revenueDelta = prev > 0 ? { value: ((k.revenue_month - prev) / prev) * 100, label: 'vs. mês anterior' } : null;
  const totalReservations = daily.reduce((a, d) => a + d.reservations, 0);
  const ticket = totalReservations ? k.revenue_month / totalReservations : 0;
  const occupancy = k.consoles_available ? Math.min(100, ((k.consoles_busy ?? 0) / k.consoles_available) * 100) : 0;
  const availability = k.consoles_total ? (k.consoles_available / k.consoles_total) * 100 : 0;
  const idle = Math.max(0, (k.consoles_available ?? 0) - (k.consoles_busy ?? 0));
  const attention = (k.payments_pending ?? 0) + (k.incidents_open ?? 0) + (k.deliveries_failed ?? 0) + (k.reservations_needing_resolution ?? 0) + (k.cancellation_requests_open ?? 0);
  const trend = {
    revenue: { label: 'Receita', values: daily.map((d) => d.revenue_cents), format: (v: number) => money(v) },
    minutes: { label: 'Minutos vendidos', values: daily.map((d) => d.minutes), format: (v: number) => minutesText(v) },
    reservations: { label: 'Reservas confirmadas', values: daily.map((d) => d.reservations), format: (v: number) => number.format(v) },
  }[metric];

  return (
    <div className="stack">
      <Field label="Origem dos indicadores financeiros"><select value={view ?? 'real'} onChange={(e) => setView(e.target.value as Origin)}><option value="real">Pagamentos reais</option><option value="test">Teste e simulação</option><option value="unpaid">Sem pagamento no provedor</option></select></Field>
      {openedInTest && <p className="small muted" role="status">Pagamentos reais estão desligados: mostrando "Teste e simulação".</p>}
      <header className="viz-hero">
        <div>
          <span className="viz-hero-eyebrow"><i aria-hidden />{isCurrentPeriod ? 'Ao vivo · atualiza a cada 15 s' : 'Histórico'}</span>
          <h1>Visão geral</h1>
          <p>Indicadores da operação{seesMoney ? ', reservas e receita' : ' e reservas'} · <span style={{ textTransform: 'capitalize' }}>{MONTHS[Number(month) - 1]}</span> de {year}</p>
        </div>
        <div className="viz-hero-actions">
          {seesMoney && <ExportButtons disabled={!data}
            onPdf={() => downloadReportPdf(exportHeader.title, `Período dos indicadores mensais: ${periodLabel}`, reportData, `timedefora-visao-geral-${period}.pdf`)}
            onExcel={() => exportExcel(`visao-geral-${period}`, reportData, exportHeader)} />}
        </div>
      </header>
      <StripeBalanceRow />
      <ErrorBox error={error} onRetry={reload} />
      <form className="viz-filterbar" onSubmit={(e) => {
        e.preventDefault();
        const nextYear = String(Number(yearDraft)).padStart(4, '0');
        const nextMonth = nextYear === currentYear && monthDraft > currentMonth ? currentMonth : monthDraft;
        setMonthDraft(nextMonth);
        setAsked(true);
        setPeriod(`${nextYear}-${nextMonth}`);
        setSearch(searchDraft);
        setKind(kindDraft);
      }}>
        <Field label="Mês"><select className="overview-month" value={monthDraft} onChange={(e) => setMonthDraft(e.target.value)}>
          {MONTHS.map((name, i) => {
            const code = String(i + 1).padStart(2, '0');
            return <option key={code} value={code} disabled={Number(yearDraft) === Number(currentYear) && code > currentMonth}>{name}</option>;
          })}
        </select></Field>
        <Field label="Ano"><input type="number" required min={1} max={currentYear} value={yearDraft} onChange={(e) => setYearDraft(e.target.value)} /></Field>
        <Field label="Buscar console, jogo ou alerta"><input type="search" value={searchDraft} onChange={(e) => setSearchDraft(e.target.value)} /></Field>
        <Field label="Tipo de incidente"><select value={kindDraft} onChange={(e) => setKindDraft(e.target.value)}>
          <option value="">Todos</option>{Object.entries(INCIDENT).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></Field>
        <BusyButton className="btn primary" type="submit" busy={asked && loading} busyLabel="Aplicando…">Aplicar</BusyButton>
      </form>
      {!data && !error && <div className="viz-kpis">{Array.from({ length: 4 }, (_, i) => <Skeleton key={i} h={118} />)}</div>}
      {!data && !error && <Skeleton h={300} />}
      {noPeriodData && <Empty>Nenhum registro em {periodLabel}.</Empty>}

      {data && <>
        <div className="viz-kpis">
          {seesMoney && <KpiCard index={0} icon={Wallet} tone={SERIES[0]} label="Receita no mês" value={money(k.revenue_month)} delta={revenueDelta}
            spark={daily.map((d) => d.revenue_cents)} hint={isCurrentPeriod ? `Hoje: ${money(k.revenue_today)}` : undefined} />}
          <KpiCard index={1} icon={Clock3} tone={SERIES[1]} label="Tempo vendido" value={minutesText(k.minutes_sold_month)} spark={daily.map((d) => d.minutes)} />
          {seesMoney && <KpiCard index={2} icon={TrendingUp} tone={SERIES[3]} label="Ticket médio" value={money(Math.round(ticket))}
            hint={`${number.format(totalReservations)} reservas confirmadas`} spark={daily.map((d) => d.reservations)} />}
          {isCurrentPeriod ? <>
            <KpiCard index={3} icon={MonitorPlay} tone={SERIES[2]} label="Sessões ativas agora" value={number.format(k.sessions_active)}
              hint={`${number.format(k.queue_waiting)} na fila`} />
            <KpiCard index={4} icon={Users} tone={SERIES[4]} label="Usuários" value={number.format(k.users_total)}
              hint={`${number.format(k.users_online)} online (15 min)`} />
          </> : null}
        </div>

        <div className="viz-grid">
          <VizCard index={1} className="viz-span-8" title="Evolução diária" subtitle="Toque ou passe o mouse para ver o valor de cada dia" icon={Activity}
            action={<div className="viz-segment" role="group" aria-label="Métrica do gráfico">
              {([['revenue', 'Receita'], ['minutes', 'Minutos'], ['reservations', 'Reservas']] as const).filter(([key]) => seesMoney || key !== 'revenue').map(([key, label]) =>
                <button key={key} type="button" aria-pressed={metric === key} onClick={() => setMetric(key)}>{label}</button>)}
            </div>}>
            <TrendChart key={metric} title={trend.label} labels={daily.map((d) => dayLabel(d.day))}
              series={[{ key: metric, label: trend.label, color: metric === 'revenue' ? SERIES[0] : metric === 'minutes' ? SERIES[1] : SERIES[3], values: trend.values }]}
              format={trend.format} axis={metric === 'revenue' ? moneyAxis : compact} />
          </VizCard>
          {isCurrentPeriod ? <VizCard index={2} className="viz-span-4" title="Consoles agora" subtitle={`${number.format(k.consoles_total)} cadastrados`} icon={Monitor}>
            <Donut center={number.format(k.consoles_total)} sub="consoles" parts={[
              { label: 'Livres', value: idle, color: STATUS_TONE.good },
              { label: 'Em uso', value: k.consoles_busy, color: SERIES[3] },
              { label: 'Manutenção', value: k.consoles_maintenance, color: STATUS_TONE.warning },
              { label: 'Offline/degradados', value: k.consoles_offline, color: STATUS_TONE.critical },
              { label: 'Não publicados', value: Math.max(0, k.consoles_total - idle - k.consoles_busy - k.consoles_maintenance - k.consoles_offline), color: STATUS_TONE.neutral },
            ]} />
            <div className="viz-gauges">
              <Gauge value={availability} label="Disponibilidade" color={STATUS_TONE.good} />
              <Gauge value={occupancy} label="Ocupação" color={SERIES[3]} />
            </div>
          </VizCard> : <VizCard index={2} className="viz-span-4" title="Resumo do mês" icon={Wallet}>
            <div className="viz-status-row">
              {seesMoney && <span className="viz-chip"><i style={{ background: SERIES[0] }} />Receita <b>{money(k.revenue_month)}</b></span>}
              <span className="viz-chip"><i style={{ background: SERIES[1] }} />Minutos <b>{number.format(k.minutes_sold_month)}</b></span>
              <span className="viz-chip"><i style={{ background: SERIES[3] }} />Reservas <b>{number.format(totalReservations)}</b></span>
            </div>
          </VizCard>}

          <VizCard index={3} className="viz-span-6" title="Jogos mais reservados" subtitle="Reservas confirmadas no mês" icon={Gamepad2}>
            <BarList rows={(games ?? []).map((g) => ({ label: g.title, value: g.reservations, note: seesMoney ? money(g.revenue_cents) : undefined }))}
              format={(v) => `${number.format(v)} reserva${v === 1 ? '' : 's'}`} color={SERIES[0]} empty="Nenhuma reserva no período." />
          </VizCard>
          <VizCard index={4} className="viz-span-6" title="Utilização por console" subtitle="Minutos reservados no mês" icon={Monitor}>
            <BarList rows={(consoles ?? []).map((c) => ({ label: c.name, value: c.minutes }))} format={minutesText} color={SERIES[1]}
              empty="Nenhum uso registrado no período." />
          </VizCard>

          {isCurrentPeriod && <VizCard index={5} className="viz-span-6 viz-attention" title="Precisa de atenção" subtitle={attention ? `${number.format(attention)} item(ns) pendente(s)` : 'Tudo em dia'} icon={AlarmClock}>
            <BarList rows={[
              { label: 'Pagamentos pendentes', value: k.payments_pending, href: canOpen('financeiro') ? `/admin/financeiro?situacao=pendentes&view=${view}` : undefined },
              { label: 'Incidentes abertos', value: k.incidents_open, href: '/admin/sessoes#incidentes' },
              { label: 'E-mails com falha', value: k.deliveries_failed, href: canOpen('notificacoes') ? '/admin/notificacoes?status=failed' : undefined },
              { label: 'Reservas em resolução', value: k.reservations_needing_resolution, href: '/admin/reservas?status=needs_resolution' },
              { label: 'Cancelamentos a analisar', value: k.cancellation_requests_open, href: '/admin/reservas#cancelamentos' },
            ].filter((r) => r.value > 0)} color={STATUS_TONE.warning} empty="Nenhuma pendência. 🎉" />
            <div className="viz-status-row">
              <span className="viz-chip"><CreditCard size={14} aria-hidden />Pagamentos <b>{number.format(k.payments_pending)}</b></span>
              <span className="viz-chip"><MailWarning size={14} aria-hidden />E-mails <b>{number.format(k.deliveries_failed)}</b></span>
              <span className="viz-chip"><ListOrdered size={14} aria-hidden />Fila <b>{number.format(k.queue_waiting)}</b></span>
              <span className="viz-chip"><Wrench size={14} aria-hidden />Manutenção <b>{number.format(k.consoles_maintenance)}</b></span>
            </div>
          </VizCard>}
          {isCurrentPeriod && <TurnBudgetCard />}
          <VizCard index={6} className="viz-span-12" title="Alertas e incidentes abertos"
            subtitle={alerts?.length ? `${alerts.length} no período` : undefined} icon={CircleAlert}>
            {alerts?.length ? <ul className="viz-alerts">{alerts.map((a, i) => <li key={a.id} style={{ '--i': i } as React.CSSProperties}>
              <CircleAlert size={16} aria-hidden />
              <div><b>{incidentName(a.kind)}</b><span>{a.description}</span></div>
              <time dateTime={a.started_at}>{dateTime(a.started_at)}</time>
            </li>)}</ul> : <p className="small muted viz-empty">Nenhum alerta aberto. ✅</p>}
          </VizCard>
        </div>
      </>}
    </div>
  );
}
