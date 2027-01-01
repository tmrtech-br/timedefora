'use client';
import DateFilter from '@/components/DateFilter';
import { exportExcel } from './exportReport';
import { ExportButtons } from './AdminHeader';
import { useState } from 'react';
import { BadgePercent, CalendarRange, Clock3, CreditCard, Gamepad2, Monitor, ReceiptText, RotateCcw, ShieldAlert, TrendingUp, UserX, Wallet } from 'lucide-react';
import { BarList, Donut, KpiCard, moneyAxis, SERIES, STATUS_TONE, TrendChart, VizCard } from './charts';
import { Alert, Field, StatusPill } from '@/components/ui';
import { toast } from '@/components/Toaster';
import { ApiError, get, post } from '@/lib/api';
import { downloadReportPdf } from '@/lib/reportPdf';
import { useApi } from '@/lib/hooks';
import { type Origin, useOrigin } from '@/lib/useOrigin';
import { PAGE_SIZE, usePaged } from '@/lib/usePaged';
import { useReveal } from '@/lib/useScrollTo';
import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { dateTime, moneyWithCents as money, PAYMENT_STATUS } from '@/lib/format';
import { DataTable, DropdownActions, Pager, useAction, useAsk } from './common';
import { LIVE_REFUND, LiveRefundNotice, type LiveSession, NEEDS_CONFIRMATION } from './liveRefund';

type R = Record<string, unknown>;
type Sum = { daily?: { day: string; gross_cents: number; refunds_cents: number }[]; payments_by_status?: { status: string; count: number; amount_cents: number }[];
  revenue_by_provider?: { provider: string; count: number; amount_cents: number }[]; revenue_by_game: R[]; revenue_by_console: R[]; gross_cents: number; refunds_cents: number; net_cents: number; chargebacks: number; minutes_played: number; sessions: number; no_shows: number };

const PROVIDER: Record<string, string> = { mercadopago: 'Mercado Pago', simulated: 'Simulado', manual: 'Manual' };
const REFUND_STATUS: Record<string, string> = { requested: 'Solicitado', processing: 'Em processamento', completed: 'Concluído', failed: 'Falhou' };
const WEBHOOK_STATUS: Record<string, string> = { received: 'Recebido', processed: 'Processado', ignored: 'Ignorado', failed: 'Falhou' };
const label_of = (map: Record<string, string>, value: unknown) => map[String(value)] ?? String(value);

const CSV_REPORTS = { payments: 'Pagamentos', reservations: 'Reservas', sessions: 'Sessões', refunds: 'Reembolsos' };

function financialTables(report: Sum) {
  return [
    { title: 'Resumo financeiro', headers: ['Indicador', 'Valor'], rows: [
      ['Receita bruta', money(report.gross_cents)], ['Reembolsos', money(report.refunds_cents)], ['Receita líquida', money(report.net_cents)],
      ['Contestações', report.chargebacks], ['Sessões', report.sessions], ['Minutos jogados', report.minutes_played], ['Ausências', report.no_shows],
    ] },
    { title: 'Receita por jogo', headers: ['Jogo', 'Pagamentos', 'Receita'],
      rows: report.revenue_by_game.map((row) => [String(row.title), Number(row.payments), money(Number(row.revenue_cents))]) },
    { title: 'Receita por console', headers: ['Console', 'Minutos vendidos', 'Receita'],
      rows: report.revenue_by_console.map((row) => [String(row.name), Number(row.minutes_sold), money(Number(row.revenue_cents))]) },
  ];
}

const shift = (iso: string, days: number) => new Date(Date.parse(iso + 'T12:00:00Z') + days * 864e5).toISOString().slice(0, 10);

export default function Finance() {
  const today = new Date(Date.now() - 3 * 3600e3).toISOString().slice(0, 10);
  const [from, setFrom] = useState(today.slice(0, 8) + '01');
  const [to, setTo] = useState(today);
  const params = useSearchParams();
  const asked = params?.get('view');
  // o ?view= do link vale sobre a origem automática
  const { view, setView, openedInTest } = useOrigin(asked === 'real' || asked === 'test' || asked === 'unpaid' ? asked : null);
  const onlyPending = params?.get('situacao') === 'pendentes';
  const rangeErr = !from || !to ? 'Informe as duas datas.' : from > to ? 'A data inicial não pode ser maior que a data final.' : '';
  const range = rangeErr || !view ? '' : `date_from=${new Date(from + 'T00:00:00-03:00').toISOString()}&date_to=${new Date(to + 'T23:59:59-03:00').toISOString()}&view=${view}`;
  const sum = useApi<Sum>(!range ? null : `/admin/reports/summary?${range}`);
  // o servidor novo filtra os pendentes antes de paginar; com a API antiga a tela filtra a lista inteira
  const isPending = (r: R) => r.status === 'created' || r.status === 'pending';
  const pays = usePaged<R>(view ? `/admin/payments?view=${view}${onlyPending ? '&pending=true' : ''}` : null, 300, 0, PAGE_SIZE,
    onlyPending ? (rows: R[]) => rows.filter(isPending) : undefined);
  const payments = useReveal(onlyPending, Boolean(pays.rows));
  const refunds = usePaged<R>(view ? `/admin/refunds?view=${view}` : null, 300);

  const hooks = useApi<R[]>('/admin/webhooks');
  const { run, msg, busy } = useAction();
  const [ask, askDialog] = useAsk();
  return (
    <div className="stack">
      <header className="viz-hero">
        <div><span className="viz-hero-eyebrow"><i aria-hidden />Financeiro</span><h1>Financeiro e relatórios</h1>
          <p>{from.split('-').reverse().join('/')} a {to.split('-').reverse().join('/')} · horário de Brasília</p></div>
        <div className="viz-hero-actions">
          <ExportButtons disabled={busy || !range}
            onPdf={() => void run(async () => {
              const report = await get<Sum>(`/admin/reports/summary?${range}`);
              downloadReportPdf('Relatório financeiro', `${from.split('-').reverse().join('/')} a ${to.split('-').reverse().join('/')}`,
                financialTables(report), `timedefora-financeiro-${from}-${to}.pdf`);
            }, 'Relatório PDF gerado.')}
            onExcel={() => void run(async () => {
              const report = await get<Sum>(`/admin/reports/summary?${range}`);
              exportExcel(`timedefora-financeiro-${from}-${to}`, financialTables(report), { title: 'Relatório financeiro',
                subtitle: `${from.split('-').reverse().join('/')} a ${to.split('-').reverse().join('/')}` });
            }, 'Planilha gerada.')} />
        </div>
      </header>
      {msg}
      <div className="viz-filterbar">
        <Field label="Origem dos relatórios"><select value={view ?? 'real'} onChange={(e) => setView(e.target.value as Origin)}>
          <option value="real">Pagamentos reais</option><option value="test">Teste e simulação</option><option value="unpaid">Sem pagamento no provedor</option>
        </select></Field>
        <DateFilter label="Data inicial" max={to || undefined} value={from} onChange={setFrom} />
        <DateFilter label="Data final" min={from || undefined} value={to} onChange={setTo} />
        <div className="viz-segment" role="group" aria-label="Períodos rápidos">
          {([['Hoje', 0], ['7 dias', 6], ['30 dias', 29], ['Mês', -1]] as const).map(([label, days]) => <button key={label} type="button"
            aria-pressed={days === -1 ? from === today.slice(0, 8) + '01' && to === today : to === today && from === shift(today, -days)}
            onClick={() => { setTo(today); setFrom(days === -1 ? today.slice(0, 8) + '01' : shift(today, -days)); }}>{label}</button>)}
        </div>
        {range && <div className="row finance-csv">{Object.entries(CSV_REPORTS).map(([kind, label]) =>
          <a key={kind} className="btn sm" href={`/api/admin/reports/export.csv?kind=${kind}&${range}`}>{label} (CSV)</a>)}</div>}
      </div>
      {openedInTest && <p className="small muted" role="status">Pagamentos reais estão desligados: mostrando "Teste e simulação".</p>}
      {rangeErr && <Alert inline kind="error">{rangeErr}</Alert>}
      {!sum.data && !rangeErr && !sum.error && <div className="viz-kpis">{Array.from({ length: 4 }, (_, i) => <div key={i} className="skeleton" style={{ height: 118 }} />)}</div>}
      {sum.error && <Alert inline kind="error">{sum.error.message}</Alert>}
      {sum.data && !rangeErr && (() => {
        const d = sum.data;
        const days = d.daily ?? [];
        const refundRate = d.gross_cents ? (d.refunds_cents / d.gross_cents) * 100 : 0;
        const ticket = d.sessions ? d.net_cents / d.sessions : 0;
        const label = (iso: string) => iso.slice(8, 10) + '/' + iso.slice(5, 7);
        const statusTone: Record<string, string> = { approved: STATUS_TONE.good, refunded: SERIES[3], pending: STATUS_TONE.warning, created: STATUS_TONE.warning,
          rejected: STATUS_TONE.critical, cancelled: STATUS_TONE.neutral, expired: STATUS_TONE.neutral, charged_back: STATUS_TONE.critical };
        const statusParts = (d.payments_by_status ?? []).slice(0, 5).map((p) => ({ label: PAYMENT_STATUS[p.status] ?? p.status, value: p.count, color: statusTone[p.status] ?? STATUS_TONE.neutral }));
        const totalPayments = (d.payments_by_status ?? []).reduce((a, p) => a + p.count, 0);
        return <>
          <div className="viz-kpis">
            <KpiCard index={0} icon={Wallet} tone={SERIES[0]} label="Receita bruta" value={money(d.gross_cents)} spark={days.map((x) => x.gross_cents)} />
            <KpiCard index={1} icon={TrendingUp} tone={SERIES[1]} label="Receita líquida" value={money(d.net_cents)}
              spark={days.map((x) => x.gross_cents - x.refunds_cents)} hint="Bruta − reembolsos" />
            <KpiCard index={2} icon={RotateCcw} tone={SERIES[2]} label="Reembolsos" value={money(d.refunds_cents)}
              hint={`${refundRate.toLocaleString('pt-BR', { maximumFractionDigits: 1 })}% da receita bruta`} spark={days.map((x) => x.refunds_cents)} />
            <KpiCard index={3} icon={BadgePercent} tone={SERIES[3]} label="Ticket médio por sessão" value={money(Math.round(ticket))} hint={`${d.sessions} sessões`} />
            <KpiCard index={4} icon={Clock3} tone={SERIES[4]} label="Minutos jogados" value={Number(d.minutes_played).toLocaleString('pt-BR')} />
          </div>
          <div className="viz-grid">
            <VizCard index={1} className="viz-span-8" title="Receita × reembolsos por dia" subtitle="Toque ou passe o mouse para comparar cada dia" icon={CalendarRange}>
              <TrendChart title="Receita bruta e reembolsos por dia" labels={days.map((x) => label(x.day))} format={(v) => money(v)} axis={moneyAxis} series={[
                { key: 'gross', label: 'Receita bruta', color: SERIES[0], values: days.map((x) => x.gross_cents) },
                { key: 'refunds', label: 'Reembolsos', color: SERIES[2], values: days.map((x) => x.refunds_cents) },
              ]} />
            </VizCard>
            <VizCard index={2} className="viz-span-4" title="Pagamentos por situação" subtitle={`${totalPayments} no período`} icon={ReceiptText}>
              {statusParts.length ? <Donut center={String(totalPayments)} sub="pagamentos" parts={statusParts} /> : <p className="small muted viz-empty">Nenhum pagamento no período.</p>}
            </VizCard>
            <VizCard index={3} className="viz-span-6" title="Receita por jogo" icon={Gamepad2}>
              <BarList rows={d.revenue_by_game.map((r) => ({ label: String(r.title), value: Number(r.revenue_cents), note: `${r.payments} pagamento(s)` }))}
                format={(v) => money(v)} color={SERIES[0]} visible={3} />
            </VizCard>
            <VizCard index={4} className="viz-span-6" title="Receita por console" icon={Monitor}>
              <BarList rows={d.revenue_by_console.map((r) => ({ label: String(r.name), value: Number(r.revenue_cents), note: `${r.minutes_sold} min vendidos` }))}
                format={(v) => money(v)} color={SERIES[1]} visible={3} />
            </VizCard>
            <VizCard index={5} className="viz-span-6" title="Meios de pagamento" subtitle="Pagamentos aprovados" icon={CreditCard}>
              <BarList rows={(d.revenue_by_provider ?? []).map((r) => ({ label: label_of(PROVIDER, r.provider),
                value: r.amount_cents, note: `${r.count} pagamento(s)` }))} format={(v) => money(v)} color={SERIES[3]} visible={3} />
            </VizCard>
            <VizCard index={6} className="viz-span-6" title="Riscos do período" icon={ShieldAlert}>
              <div className="viz-status-row">
                <span className="viz-chip"><ShieldAlert size={14} aria-hidden />Contestações <b>{d.chargebacks}</b></span>
                <span className="viz-chip"><UserX size={14} aria-hidden />Ausências <b>{d.no_shows}</b></span>
                <span className="viz-chip"><RotateCcw size={14} aria-hidden />Taxa de reembolso <b>{refundRate.toLocaleString('pt-BR', { maximumFractionDigits: 1 })}%</b></span>
              </div>
            </VizCard>
          </div>
        </>;
      })()}
      <section ref={payments} className="card"><h2>Pagamentos</h2>
        {onlyPending && <p className="small">Mostrando só os pagamentos pendentes. <Link className="link-purple" href="/admin/financeiro">Ver todos</Link></p>}
        <DataTable limit={PAGE_SIZE} rows={pays.rows} error={pays.error?.message} cols={[['Data', (r) => dateTime(String(r.created_at))], ['Reserva', (r) => String(r.reservation_code)], ['Usuário', (r) => String(r.username)],
        ['Provedor', (r) => label_of(PROVIDER, r.provider)], ['Valor', (r) => money(Number(r.amount_cents))], ['Status', (r) => <><StatusPill status={String(r.status)} map={PAYMENT_STATUS} />{r.live_session ? <>{' '}<span className="pill amber">{(r.live_session as LiveSession).forced_end_at ? 'Encerrando' : 'Em partida'}</span></> : null}</>],
        ['', (r) => r.status === 'approved' || r.provider === 'mercadopago' ? <DropdownActions label={`Ações do pagamento ${String(r.reservation_code)}`} actions={[
          ...(r.status === 'approved' ? [{ id: 'refund', label: 'Reembolsar', execute: async () => {
            const max = Number(r.amount_cents) / 100;
            const v = await ask({ title: `Reembolsar ${String(r.reservation_code)}?`, label: 'Valor do reembolso (R$)', inputMode: 'decimal', minLength: 1,
              defaultValue: max.toFixed(2).replace('.', ','), confirm: 'Continuar', message: `Pago: ${money(Number(r.amount_cents))}. O reembolso integral cancela a reserva ainda não usada. Para reembolso parcial, informe um valor menor.`,
              validate: (x) => { const n = Number(x.replace(',', '.')); return !Number.isFinite(n) || n <= 0 ? 'Informe um valor maior que zero.' : n > max ? `O máximo é ${money(Number(r.amount_cents))}.` : null; } });
            if (v === null) return;
            const cents = Math.round(Number(v.replace(',', '.')) * 100);
            const partial = cents + Number(r.refunded_cents || 0) < Number(r.amount_cents);
            const live = !partial && r.live_session && !(r.live_session as LiveSession).forced_end_at
              ? { ...(r.live_session as LiveSession), username: String(r.username), code: String(r.reservation_code) } : null;
            const askReason = (session: LiveSession | null, previous = '') => ask(session
              ? { ...LIVE_REFUND, label: 'Motivo (registrado na auditoria)', defaultValue: previous, message: <LiveRefundNotice session={session} amount={`${money(cents)} (integral)`} /> }
              : { title: 'Motivo do reembolso', label: 'Motivo (registrado na auditoria)', danger: true, confirm: `Reembolsar R$ ${v}`,
                message: partial && r.live_session ? 'Reembolso parcial: a partida em andamento continua.' : undefined });
            const reason = await askReason(live);
            if (!reason) return;
            const intent_id = crypto.randomUUID();
            let done = '';
            await run(async () => {
              const send = (why: string, confirmed: boolean) => post<{ status: string }>(`/admin/payments/${r.id}/refund`, { amount_cents: cents, reason: why, intent_id, confirm_active_session: confirmed });
              let ending: LiveSession | null = live;
              let result: { status: string };
              try { result = await send(reason, Boolean(live)); }
              catch (e) {
                // A partida começou depois que a tabela foi carregada.
                if (!(e instanceof ApiError) || e.code !== NEEDS_CONFIRMATION) throw e;
                ending = e.data.session as LiveSession;
                const again = await askReason(ending, reason);
                if (!again) return;
                result = await send(again, true);
              }
              pays.reload(); refunds.reload();
              if (result.status === 'failed') throw new Error(ending ? 'O provedor recusou o estorno; a partida continua.' : 'O provedor recusou o estorno.');
              done = !ending ? 'Reembolso processado.'
                : result.status === 'completed' ? `Reembolso processado. O jogador foi avisado; a sessão de ${ending.username} encerra em 1 minuto.`
                  : `Estorno aguardando o Mercado Pago. A sessão de ${ending.username} só encerra 1 minuto depois da confirmação.`;
            });
            if (done) toast('ok', done);
          } }] : []),
          ...(r.provider === 'mercadopago' ? [{ id: 'reconcile', label: 'Conciliar', execute: () => run(async () => { await post(`/admin/payments/${r.id}/reconcile`); pays.reload(); }, 'Conciliado.') }] : []),
        ]} /> : null]]} /><Pager list={pays} /></section>
      <section className="card"><h2>Reembolsos</h2><DataTable limit={PAGE_SIZE} rows={refunds.rows} error={refunds.error?.message} cols={[['Data', (r) => dateTime(String(r.created_at))], ['Reserva', (r) => String(r.reservation_code)], ['Valor', (r) => money(Number(r.amount_cents))], ['Motivo', (r) => String(r.reason)], ['Status', (r) => label_of(REFUND_STATUS, r.status)], ['', (r) => ['failed', 'completed'].includes(String(r.status)) && r.obligation_id && Number(r.retry_remaining_cents) > 0 ? <DropdownActions label={`Ações do reembolso ${String(r.reservation_code)}`} actions={[{ id: 'retry', label: 'Reembolsar saldo', execute: async () => {
        const reason = await ask({ title: 'Reembolsar o saldo desta obrigação?', label: 'Motivo (registrado na auditoria)',
          message: `A tentativa usa a mesma obrigação e o saldo de ${money(Number(r.retry_remaining_cents))}.`, confirm: 'Continuar', danger: true });
        if (!reason) return;
        const intent_id = crypto.randomUUID();
        await run(async () => {
          let approvedReason = reason;
          const send = (confirmed: boolean) => post<{ status: string }>(`/admin/payments/${r.payment_id}/refund`,
            { amount_cents: Number(r.retry_remaining_cents), reason: approvedReason, intent_id, obligation_id: r.obligation_id, confirm_active_session: confirmed });
          let result: { status: string };
          try { result = await send(false); }
          catch (e) {
            if (!(e instanceof ApiError) || e.code !== NEEDS_CONFIRMATION) throw e;
            const session = e.data.session as LiveSession;
            const confirm = await ask({ ...LIVE_REFUND, label: 'Confirme o motivo', defaultValue: reason,
              message: <LiveRefundNotice session={session} amount={money(Number(r.retry_remaining_cents))} /> });
            if (!confirm) return;
            approvedReason = confirm;
            result = await send(true);
          }
          pays.reload(); refunds.reload();
          if (result.status === 'failed') throw new Error('O provedor recusou o reembolso.');
          toast('ok', result.status === 'completed' ? 'Reembolso processado.' : 'Reembolso solicitado.');
        });
      } }]} /> : null]]} /><Pager list={refunds} /></section>
      <section className="card"><h2>Webhooks recebidos</h2><DataTable limit={5} rows={hooks.data} error={hooks.error?.message} cols={[['Recebido', (r) => dateTime(String(r.received_at))], ['Provedor', (r) => label_of(PROVIDER, r.provider)], ['Recurso', (r) => String(r.resource_id)],
        ['Assinatura', (r) => (r.signature_valid ? 'válida' : 'inválida')], ['Processamento', (r) => label_of(WEBHOOK_STATUS, r.processing_status)], ['Erro', (r) => String(r.error || '')]]} /></section>
      {askDialog}
    </div>
  );
}
