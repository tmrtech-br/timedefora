'use client';
import { useMemo, useState } from 'react';
import { CalendarCheck, CircleDollarSign, Clock3, FileDown, Gamepad2, Hourglass, PieChart, TrendingUp, Wallet } from 'lucide-react';
import { Alert } from '@/components/ui';
import { dateTime, money } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { downloadReportPdf } from '@/lib/reportPdf';
import { DataTable } from '@/components/admin/common';
import DateFilter from '@/components/DateFilter';
import { BarList, Donut, Gauge, KpiCard, moneyAxis, SERIES, STATUS_TONE, TrendChart, VizCard } from '@/components/admin/charts';

type Row = { code: string; status: string; minutes: number; total_cents: number; starts_at: string; game: string; console: string; day: string;
  seconds_used: number | null; end_reason: string | null; owner_cents: number | null; settlement_status: string | null; payout_status: string | null;
  settlement_notice?: string | null; test_only?: boolean };
type Report = { date_from: string; date_to: string; consoles: { id: string; name: string }[]; rows: Row[] };
const STATUS: Record<string, string> = { confirmed: 'Na fila', active: 'Jogando', completed: 'Concluída', no_show: 'Ausência', cancelled: 'Cancelada',
  needs_resolution: 'Em resolução', refunded: 'Reembolsada' };
const day = (iso: string) => iso.split('-').reverse().slice(0, 2).join('/');
/** Card 503 (O1): por que a linha ainda não tem valor. */
const noEarning = (status: string) => ['cancelled', 'refunded', 'expired'].includes(status) ? 'sem ganho: reserva cancelada ou reembolsada'
  : ['confirmed', 'active'].includes(status) ? 'apurado depois da sessão' : 'sem valor apurado';

const heldContext = (reason: string | null) => reason === 'no_show' ? ' Sobre a sessão: o jogador não apareceu.'
  : reason === 'failure' ? ' Sobre a sessão: falha durante a sessão.' : reason === 'admin' ? ' Sobre a sessão: encerrada pela equipe.' : '';

/** Dashboard do proprietário: indicadores, gráficos e reservas do período, com filtros e exportação em PDF. */
export default function OwnerDashboard() {
  const [filters, setFilters] = useState({ date_from: '', date_to: '', console_id: '' });
  const qs = new URLSearchParams(Object.entries(filters).filter(([, v]) => v)).toString();
  const rep = useApi<Report>(`/owner/report${qs ? `?${qs}` : ''}`, 60000);
  const rows = rep.data?.rows ?? [];
  const k = useMemo(() => {
    const done = rows.filter((r) => r.status === 'completed');
    const earned = rows.reduce((s, r) => s + (['eligible', 'paid'].includes(r.settlement_status ?? '') ? r.owner_cents ?? 0 : 0), 0);
    const received = rows.reduce((s, r) => s + (r.settlement_status === 'paid' ? r.owner_cents ?? 0 : 0), 0);
    return {
      reservas: rows.length, sessoes: done.length,
      minutos: Math.round(rows.reduce((s, r) => s + (r.seconds_used ?? 0), 0) / 60),
      faturamento: rows.filter((r) => !r.test_only && !['cancelled', 'refunded'].includes(r.status)).reduce((s, r) => s + r.total_cents, 0),
      testes: rows.filter((r) => r.test_only).length,
      ganho: earned, recebido: received, aReceber: earned - received,
      ocupacaoMedia: done.length ? Math.round(done.reduce((s, r) => s + Math.min(1, (r.seconds_used ?? 0) / (r.minutes * 60)), 0) / done.length * 100) : 0,
    };
  }, [rows]);
  // Card 503 (O2): retidos não entram em "A receber"; a lista mostra quais são e o motivo (só o que o portal já informa).
  const held = rows.filter((r) => r.settlement_status === 'held');
  const byDay = useMemo(() => {
    const m = new Map<string, { n: number; c: number }>();
    rows.forEach((r) => { const x = m.get(r.day) ?? { n: 0, c: 0 }; x.n += 1; x.c += r.owner_cents ?? 0; m.set(r.day, x); });
    return [...m.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([d, x]) => ({ day: d, ...x }));
  }, [rows]);
  const byGame = useMemo(() => {
    const m = new Map<string, { min: number; c: number }>();
    rows.forEach((r) => { const x = m.get(r.game) ?? { min: 0, c: 0 }; x.min += Math.round((r.seconds_used ?? 0) / 60); x.c += r.owner_cents ?? 0; m.set(r.game, x); });
    return [...m.entries()].sort((a, b) => b[1].c - a[1].c);
  }, [rows]);
  // Série diária contínua (dias sem reserva aparecem com zero).
  const series = useMemo(() => {
    if (!rep.data) return [];
    const out: { day: string; n: number; c: number }[] = [];
    const found = new Map(byDay.map((d) => [d.day, d]));
    for (let t = Date.parse(rep.data.date_from + 'T12:00:00Z'); t <= Date.parse(rep.data.date_to + 'T12:00:00Z') && out.length < 400; t += 864e5) {
      const iso = new Date(t).toISOString().slice(0, 10);
      out.push(found.get(iso) ?? { day: iso, n: 0, c: 0 });
    }
    return out;
  }, [rep.data, byDay]);
  const byStatus = useMemo(() => {
    const m = new Map<string, number>();
    rows.forEach((r) => m.set(STATUS[r.status] ?? r.status, (m.get(STATUS[r.status] ?? r.status) ?? 0) + 1));
    return [...m.entries()].map(([label, value]) => ({ label, value }));
  }, [rows]);

  function exportPdf() {
    if (!rep.data) return;
    const period = `${day(rep.data.date_from)} a ${day(rep.data.date_to)}${filters.console_id ? ` · ${rep.data.consoles.find((c) => c.id === filters.console_id)?.name ?? ''}` : ''}`;
    downloadReportPdf('Relatório do proprietário', `Período: ${period}`, [
      { title: 'Resumo', headers: ['Indicador', 'Valor'], rows: [
        ['Reservas', k.reservas], ['Sessões concluídas', k.sessoes], ['Minutos jogados', k.minutos],
        ['Faturamento das reservas (sem testes)', money(k.faturamento)], ['Meu ganho', money(k.ganho)], ['Recebido', money(k.recebido)],
        ['A receber', money(k.aReceber)], ['Aproveitamento médio do tempo', `${k.ocupacaoMedia}%`]] },
      { title: 'Por dia', headers: ['Dia', 'Reservas', 'Meu ganho'], rows: byDay.map((d) => [day(d.day), d.n, money(d.c)]) },
      { title: 'Por jogo', headers: ['Jogo', 'Minutos', 'Meu ganho'], rows: byGame.map(([g, x]) => [g, x.min, money(x.c)]) },
      { title: 'Reservas', headers: ['Reserva', 'Jogo', 'Console', 'Início', 'Situação', 'Valor'],
        rows: rows.map((r) => [r.code, r.game, r.console, dateTime(r.starts_at), STATUS[r.status] ?? r.status, `${money(r.total_cents)}${r.test_only ? ' (teste)' : ''}`]) },
    ], `relatorio-proprietario-${rep.data.date_from}-${rep.data.date_to}.pdf`);
  }

  return <section className="stack" id="dashboard">
    {rep.data && <header className="viz-hero">
      <div><span className="viz-hero-eyebrow"><i aria-hidden />Meu console</span><h1>Resumo</h1>
        <p>{day(rep.data.date_from)} a {day(rep.data.date_to)}{filters.date_from || filters.date_to ? '' : ' · últimos 30 dias'}</p></div>
      <div className="viz-hero-actions"><span className="viz-chip"><i style={{ background: STATUS_TONE.good }} />Recebido <b>{money(k.recebido)}</b></span>
        <span className="viz-chip"><i style={{ background: STATUS_TONE.warning }} />A receber <b>{money(k.aReceber)}</b></span></div>
    </header>}
    <div className="card owner-filters">
      <DateFilter label="De" value={filters.date_from} max={filters.date_to || undefined} onChange={(v) => setFilters({ ...filters, date_from: v })} />
      <DateFilter label="Até" value={filters.date_to} min={filters.date_from || undefined} onChange={(v) => setFilters({ ...filters, date_to: v })} />
      <label className="field">Console<select value={filters.console_id} onChange={(e) => setFilters({ ...filters, console_id: e.target.value })}>
        <option value="">Todos</option>{rep.data?.consoles.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
      <button className="btn" disabled={!rep.data} onClick={exportPdf}><FileDown size={16} aria-hidden />Exportar PDF</button>
    </div>
    {rep.error && <Alert inline kind="error">{rep.error.message}</Alert>}
    {!rep.data && !rep.error && <div className="viz-kpis">{Array.from({ length: 4 }, (_, i) => <div key={i} className="skeleton" style={{ height: 118 }} />)}</div>}
    {rep.data && <>
      <div className="viz-kpis">
        <KpiCard index={0} icon={Wallet} tone={SERIES[1]} label="Meu ganho" value={money(k.ganho)} spark={series.map((d) => d.c)} hint={`Recebido ${money(k.recebido)}`} />
        <KpiCard index={1} icon={CircleDollarSign} tone={SERIES[0]} label="Faturamento das sessões" value={money(k.faturamento)}
          hint={k.testes ? `Sem ${k.testes} ${k.testes === 1 ? 'reserva' : 'reservas'} de teste, que não gera ganho` : undefined} />
        <KpiCard index={2} icon={CalendarCheck} tone={SERIES[3]} label="Reservas" value={String(k.reservas)} spark={series.map((d) => d.n)} hint={`${k.sessoes} concluídas`} />
        <KpiCard index={3} icon={Clock3} tone={SERIES[2]} label="Minutos jogados" value={k.minutos.toLocaleString('pt-BR')} />
        <KpiCard index={4} icon={Hourglass} tone={SERIES[4]} label="A receber" value={money(k.aReceber)} hint={held.length ? `Fora daqui: ${held.length} retido${held.length === 1 ? '' : 's'} (${money(held.reduce((s, r) => s + (r.owner_cents ?? 0), 0))})` : 'Liberado após cada sessão concluída'} />
      </div>
      <div className="viz-grid">
        <VizCard index={1} className="viz-span-8" title="Meu ganho por dia" subtitle="Toque ou passe o mouse para ver cada dia" icon={TrendingUp}>
          <TrendChart title="Meu ganho por dia" labels={series.map((d) => day(d.day))} format={money} axis={moneyAxis}
            series={[{ key: 'ganho', label: 'Meu ganho', color: SERIES[1], values: series.map((d) => d.c) }]} />
        </VizCard>
        <VizCard index={2} className="viz-span-4" title="Reservas por situação" icon={PieChart}>
          {byStatus.length ? <Donut center={String(k.reservas)} sub="reservas" parts={byStatus.slice(0, 5).map((x, i) => ({ ...x, color: SERIES[i % SERIES.length] }))} />
            : <p className="small muted viz-empty">Nenhuma reserva no período.</p>}
          <Gauge value={k.ocupacaoMedia} label="Aproveitamento do tempo" color={STATUS_TONE.good} />
        </VizCard>
        <VizCard index={3} className="viz-span-6" title="Meu ganho por jogo" icon={Gamepad2}>
          <BarList rows={byGame.map(([g, x]) => ({ label: g, value: x.c }))} format={money} color={SERIES[0]} />
        </VizCard>
        <VizCard index={4} className="viz-span-6" title="Minutos jogados por jogo" icon={Clock3}>
          <BarList rows={byGame.map(([g, x]) => ({ label: g, value: x.min }))} format={(v) => `${v} min`} color={SERIES[3]} />
        </VizCard>
      </div>
    </>}
    {held.length > 0 && <section className="card" aria-labelledby="held-title"><h3 id="held-title" style={{ marginTop: 0 }}>Valores retidos no período</h3>
      <p className="small muted">Ainda não entram em “A receber”.</p>
      <ul className="small owner-held">{held.map((r) => <li key={r.code}>
        <b>{r.code}</b> · {r.game} · {money(r.owner_cents)} · {r.settlement_notice ?? 'Em análise pela equipe.'}{heldContext(r.end_reason)}
      </li>)}</ul>
    </section>}
    <div className="card"><h3 style={{ marginTop: 0 }}>Reservas do período</h3>
      <ul className="small muted owner-effects" aria-label="Efeito de cada situação no ganho">
        <li><b>Ausência:</b> o jogador não apareceu; o valor fica retido até a equipe analisar, e só então é liberado ou não.</li>
        <li><b>Em resolução:</b> houve um problema na reserva; nada é liberado até a decisão, e o ganho pode ser mantido, reduzido ou não ocorrer.</li>
      </ul>
      <DataTable limit={10} rows={rep.data?.rows ?? null} error={rep.error?.message} empty="Nenhuma reserva no período."
        cols={[['Reserva', (r) => r.code], ['Jogo', (r) => r.game], ['Console', (r) => r.console], ['Início', (r) => dateTime(r.starts_at)],
          ['Tempo', (r) => `${r.minutes} min`], ['Situação', (r) => STATUS[r.status] ?? r.status], ['Valor', (r) => <>{money(r.total_cents)}{r.test_only && <><br /><small className="muted">teste</small></>}</>],
          ['Meu ganho', (r) => (
            r.test_only ? <span className="small muted">Pagamento de teste: não gera ganho.</span>
            : r.settlement_status === 'rejected'
              ? <span className="small muted">{r.settlement_notice ?? 'Apuração encerrada sem repasse após revisão.'}</span>
              : r.owner_cents != null
                ? <span>{money(r.owner_cents)}{r.settlement_status === 'held' && r.settlement_notice ? <><br /><small className="muted">{r.settlement_notice}</small></> : null}</span>
                : <span className="small muted">— {noEarning(r.status)}</span>
          )]]} /></div>
  </section>;
}
