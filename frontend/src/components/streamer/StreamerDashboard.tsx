'use client';

import RefundSales from '@/components/RefundSales';
import Link from 'next/link';
import { useMemo, useState } from 'react';
import {
  AlertTriangle,
  CircleDollarSign,
  FileDown,
  Gamepad2,
  Hourglass,
  PieChart,
  Tag,
  TrendingUp,
  Wallet,
} from 'lucide-react';
import { BarList, Donut, KpiCard, moneyAxis, SERIES, STATUS_TONE, TrendChart, VizCard } from '@/components/admin/charts';
import { DataTable, Pager } from '@/components/admin/common';
import DateFilter from '@/components/DateFilter';
import { PartnershipBanner, PartnershipCard, type PartnershipData } from '@/components/streamer/Partnership';
import type { StripeView } from '@/components/StripeOnboarding';
import { toast } from '@/components/Toaster';
import { Alert, BlockError, Skeleton } from '@/components/ui';
import { get } from '@/lib/api';
import { dateTime, moneyWithCents } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { downloadReportPdf } from '@/lib/reportPdf';
import {
  availableOrigins,
  buildEarningsSeries,
  buildStreamerPdfTables,
  debtNotice,
  formatCommissionPercent,
  formatExportError,
  formatPayoutDate,
  formatSaleDate,
  groupByGame,
  groupByStatus,
  hasAnyHeldForStripeWarning,
  ORIGIN_LABEL,
  ORIGINS,
  payoutOffsetDisplay,
  pickDefaultOrigin,
  resolvePeriodDates,
  SALE_STATUS_META,
} from '@/lib/streamerPortal.mjs';
import type {
  OriginKey,
  OriginTotals,
  PeriodPreset,
  SaleSituation,
  StreamerPayoutItem,
  StreamerPayoutsPage,
  StreamerSaleItem,
  StreamerSalesPage,
  StreamerSummary,
} from '@/lib/streamerPortalTypes';
import styles from './StreamerDashboard.module.css';

const PERIOD_LABELS: Record<PeriodPreset, string> = {
  '30d': 'Últimos 30 dias',
  this_month: 'Este mês',
  last_month: 'Mês passado',
  all: 'Todo o período',
  custom: 'Personalizado',
};

const MAX_PDF_PAGES = 40;

const shortBrDate = (iso: string) => (iso ? iso.split('-').reverse().slice(0, 2).join('/') : '');

const EMPTY_TOTALS: OriginTotals = {
  disponivel_centavos: 0,
  disponivel_bruto: 0,
  aguardando_7_dias_centavos: 0,
  aguardando_24_horas_centavos: 0,
  retido_centavos: 0,
  enviado_centavos: 0,
  divida_centavos: 0,
  divida_em_aberto: 0,
};

function OriginPill({ origin }: { origin: OriginKey }) {
  if (origin === 'teste') return <span className="pill amber">TESTE</span>;
  if (origin === 'indefinida') return <span className="pill">INDEFINIDA</span>;
  return null;
}

/**
 * Card 597 (S4): Dashboard de cupons do streamer.
 * - Saldos atuais (Disponível, Aguardando, Retido, Já enviado), chips e aviso Stripe usam /streamer/summary sem filtro de período.
 * - Gráficos, uso do cupom e tabela de vendas respeitam o filtro de período selecionado.
 * - Real, teste e origem indefinida nunca são somados.
 */
export default function StreamerDashboard({
  streamerName,
  isDual = false,
  onGoBanking,
  onTermsRequired,
}: {
  streamerName?: string;
  isDual?: boolean;
  onGoBanking?: () => void;
  onTermsRequired?: () => void;
}) {
  const [period, setPeriod] = useState<PeriodPreset>('30d');
  const [customDe, setCustomDe] = useState('');
  const [customAte, setCustomAte] = useState('');
  const [situacao, setSituacao] = useState<'' | SaleSituation>('');
  const [salesPage, setSalesPage] = useState(1);
  const [payoutsPage, setPayoutsPage] = useState(1);
  const [originChoice, setOriginChoice] = useState<OriginKey | null>(null);
  const [exportingPdf, setExportingPdf] = useState(false);
  const [exportFeedback, setExportFeedback] = useState<{ kind: 'warn' | 'error'; text: string } | null>(null);

  const { de, ate } = useMemo(
    () => resolvePeriodDates(period, new Date(), customDe, customAte),
    [period, customDe, customAte],
  );

  const summaryQs = useMemo(() => {
    const qs = new URLSearchParams();
    if (de) qs.set('de', de);
    if (ate) qs.set('ate', ate);
    const str = qs.toString();
    return str ? `?${str}` : '';
  }, [de, ate]);

  const salesQs = useMemo(() => {
    const qs = new URLSearchParams();
    if (de) qs.set('de', de);
    if (ate) qs.set('ate', ate);
    qs.set('pagina', String(salesPage));
    if (situacao) qs.set('situacao', situacao);
    return `?${qs.toString()}`;
  }, [de, ate, salesPage, situacao]);

  // Saldos atuais (sem de/ate) + séries do período filtrado (quando há filtro).
  const balanceApi = useApi<StreamerSummary>('/streamer/summary', 60000);
  const periodApi = useApi<StreamerSummary>(summaryQs ? `/streamer/summary${summaryQs}` : null, 60000);
  const salesApi = useApi<StreamerSalesPage>(`/streamer/sales${salesQs}`, 60000);
  const payoutsApi = useApi<StreamerPayoutsPage>(`/streamer/payouts?pagina=${payoutsPage}`, 60000);
  const stripeApi = useApi<StripeView>('/me/stripe-account');
  // Card 666: responde também para parceria pausada ou encerrada e sem aceite pendente.
  const partnershipApi = useApi<PartnershipData>('/streamer/partnership', 60000);
  const partnership = { data: partnershipApi.data, onChanged: () => void partnershipApi.reload() };

  const balanceData = balanceApi.data;
  const periodData = summaryQs ? periodApi.data : balanceApi.data;
  const periodError = summaryQs ? periodApi.error : balanceApi.error;

  const termsBlocked = [balanceApi.error, periodApi.error, salesApi.error, payoutsApi.error].some(
    (err) => err?.code === 'streamer_terms_required',
  );
  const noHistoryBlocked = [balanceApi.error, periodApi.error, salesApi.error, payoutsApi.error].some(
    (err) => err?.code === 'streamer_no_history',
  );

  const origins = useMemo(() => availableOrigins(balanceData, periodData), [balanceData, periodData]);
  const activeOrigin = useMemo(
    () => pickDefaultOrigin(balanceData, originChoice, periodData),
    [balanceData, originChoice, periodData],
  );

  const balanceTotals = balanceData?.totais?.[activeOrigin] ?? EMPTY_TOTALS;
  const periodTotals = periodData?.totais?.[activeOrigin] ?? EMPTY_TOTALS;
  const availableGrossCents = balanceTotals.disponivel_bruto ?? balanceTotals.disponivel_centavos;

  const earningsSeries = useMemo(
    () => buildEarningsSeries(periodData, activeOrigin, de, ate),
    [periodData, activeOrigin, de, ate],
  );
  const statusParts = useMemo(
    () => groupByStatus(periodData?.por_situacao, activeOrigin),
    [periodData?.por_situacao, activeOrigin],
  );
  const gameBars = useMemo(
    () => groupByGame(periodData?.por_jogo, activeOrigin),
    [periodData?.por_jogo, activeOrigin],
  );

  const totalSalesInOrigin = useMemo(
    () => statusParts.reduce((acc, item) => acc + item.value, 0),
    [statusParts],
  );
  const couponMeta = periodData?.cupom ?? balanceData?.cupom ?? null;
  const couponUses = periodData?.cupom
    ? periodData.cupom.usos[activeOrigin] ?? 0
    : totalSalesInOrigin;

  const showStripeHeldWarn = hasAnyHeldForStripeWarning(balanceData, stripeApi.data);
  const activeDebt = useMemo(() => debtNotice(balanceData, activeOrigin), [balanceData, activeOrigin]);
  const otherOriginDebts = useMemo(
    () => (activeDebt
      ? []
      : ORIGINS.filter((o) => o !== activeOrigin)
        .map((o) => debtNotice(balanceData, o))
        .filter((item): item is NonNullable<typeof item> => item !== null)),
    [activeDebt, activeOrigin, balanceData],
  );
  const hasSharedOffset = Boolean(payoutsApi.data?.itens?.some((row) => row.abatimento_compartilhado));

  const periodSubtitle = de && ate
    ? `${shortBrDate(de)} a ${shortBrDate(ate)} · ${PERIOD_LABELS[period].toLowerCase()}`
    : PERIOD_LABELS[period];

  const waitingOnly24h = balanceTotals.aguardando_7_dias_centavos === 0 && balanceTotals.aguardando_24_horas_centavos > 0;
  const waitingLabel = waitingOnly24h ? 'Aguardando 24 horas' : 'Aguardando o prazo do pagamento';
  const waitingValue = waitingOnly24h
    ? moneyWithCents(balanceTotals.aguardando_24_horas_centavos)
    : moneyWithCents(balanceTotals.aguardando_7_dias_centavos);
  const waitingHint = waitingOnly24h
    ? 'Saldo atual · libera 24 h após a sessão'
    : balanceTotals.aguardando_24_horas_centavos > 0
      ? `+ ${moneyWithCents(balanceTotals.aguardando_24_horas_centavos)} aguardando 24 h`
      : 'Saldo atual · libera dia a dia';

  const sentHint = summaryQs
    ? `Desde o início · vendas do período: ${moneyWithCents(periodTotals.enviado_centavos)}`
    : 'Desde o início';

  const pdfReady = Boolean(
    balanceData
      && periodData
      && salesApi.data
      && payoutsApi.data
      && !balanceApi.error
      && !periodError
      && !salesApi.error
      && !payoutsApi.error
      && !exportingPdf,
  );

  async function fetchAllSales(): Promise<{ itens: StreamerSaleItem[]; total: number }> {
    const current = salesApi.data;
    if (current && current.total <= current.limite && salesPage === 1) {
      return { itens: current.itens, total: current.total };
    }
    const items: StreamerSaleItem[] = [];
    let total = current?.total ?? 0;
    const baseQs = new URLSearchParams();
    if (de) baseQs.set('de', de);
    if (ate) baseQs.set('ate', ate);
    if (situacao) baseQs.set('situacao', situacao);
    for (let p = 1; p <= MAX_PDF_PAGES; p += 1) {
      const qs = new URLSearchParams(baseQs);
      qs.set('pagina', String(p));
      const pageData = p === salesPage && current ? current : await get<StreamerSalesPage>(`/streamer/sales?${qs.toString()}`);
      total = pageData.total;
      items.push(...pageData.itens);
      if (items.length >= total || pageData.itens.length === 0) break;
    }
    return { itens: items, total };
  }

  async function fetchAllPayouts(): Promise<{ itens: StreamerPayoutItem[]; total: number }> {
    const current = payoutsApi.data;
    if (current && current.total <= current.limite && payoutsPage === 1) {
      return { itens: current.itens, total: current.total };
    }
    const items: StreamerPayoutItem[] = [];
    let total = current?.total ?? 0;
    for (let p = 1; p <= MAX_PDF_PAGES; p += 1) {
      const pageData = p === payoutsPage && current ? current : await get<StreamerPayoutsPage>(`/streamer/payouts?pagina=${p}`);
      total = pageData.total;
      items.push(...pageData.itens);
      if (items.length >= total || pageData.itens.length === 0) break;
    }
    return { itens: items, total };
  }

  async function handleExportPdf() {
    if (!pdfReady || !balanceData || !periodData) return;
    setExportingPdf(true);
    setExportFeedback(null);
    try {
      const [allSales, allPayouts] = await Promise.all([fetchAllSales(), fetchAllPayouts()]);
      const situacaoLabel = situacao ? SALE_STATUS_META[situacao].label : 'Todas';
      const couponCode = couponMeta?.code ? ` · Cupom ${couponMeta.code}` : '';
      const subtitle = `Período dos gráficos e vendas: ${periodSubtitle} · Situação: ${situacaoLabel}${couponCode}`;
      const tables = buildStreamerPdfTables({
        balanceSummary: balanceData,
        periodSummary: periodData,
        salesItems: allSales.itens,
        salesTotal: allSales.total,
        payoutItems: allPayouts.itens,
        payoutsTotal: allPayouts.total,
        formatDateTime: dateTime,
      });
      const suffix = de && ate ? `${de}-${ate}` : 'historico';
      downloadReportPdf('Relatório de cupons do streamer', subtitle, tables, `relatorio-cupons-${suffix}.pdf`);
    } catch (err) {
      const mapped = formatExportError(err, 'PDF');
      setExportFeedback({ kind: mapped.kind, text: mapped.text });
      toast(mapped.kind, mapped.text, 'streamer-pdf-error');
    } finally {
      setExportingPdf(false);
    }
  }

  if (termsBlocked) {
    return (
      <div className="stack">
      <PartnershipBanner {...partnership} />
      <section className="card stack" aria-labelledby="streamer-terms-req-title">
        <h2 id="streamer-terms-req-title" style={{ margin: 0 }}>Aceite os termos do streamer para continuar</h2>
        <Alert inline kind="warn">
          Os termos atuais da parceria de streamer ainda não foram aceitos nesta conta. Leia e aceite para liberar seu resumo de cupons e repasses.
        </Alert>
        <div className="row">
          {onTermsRequired ? (
            <button type="button" className="btn primary" onClick={onTermsRequired}>Ler e aceitar os termos</button>
          ) : (
            <Link className="btn primary" href="/streamer">Ler e aceitar os termos</Link>
          )}
        </div>
      </section>
      </div>
    );
  }

  if (noHistoryBlocked) {
    return (
      <div className="stack">
        <PartnershipBanner {...partnership} />
        <Alert inline kind="info">
          Não há histórico disponível para este cadastro de streamer.
        </Alert>
      </div>
    );
  }

  const loadingSummary = !balanceData && !balanceApi.error;
  const chartTitle = earningsSeries.mode === 'monthly' ? 'Meu ganho por mês' : 'Meu ganho por dia';
  const chartSubtitle = earningsSeries.mode === 'monthly'
    ? `${PERIOD_LABELS[period]} · agrupado por mês · toque ou passe o mouse para ver cada mês`
    : `${PERIOD_LABELS[period]} · toque ou passe o mouse para ver cada dia`;
  const multiOriginNote = origins.length > 1
    ? ' Esta tabela mostra todas as origens (identificadas por etiqueta), sem somar valores reais e de teste.'
    : '';

  return (
    <section className="stack" id="resumo-cupons" aria-label="Resumo de cupons">
      <PartnershipBanner {...partnership} />
      {loadingSummary ? (
        <div role="status" aria-label="Carregando resumo de cupons" className="stack">
          <Skeleton h={104} />
          <div className="viz-kpis">
            {Array.from({ length: 4 }, (_, i) => <div key={i} className="skeleton" style={{ height: 118 }} />)}
          </div>
        </div>
      ) : (
        <header className="viz-hero">
          <div>
            <span className="viz-hero-eyebrow">
              <i aria-hidden />
              {couponMeta?.code
                ? `Meu cupom ${couponMeta.code}`
                : streamerName
                  ? `Streamer · ${streamerName}`
                  : 'Meus cupons'}
            </span>
            <h1>Resumo de cupons</h1>
            <p>Ganhos das sessões em que o seu cupom foi usado · {periodSubtitle}</p>
          </div>
          {balanceData && (
            <div className="viz-hero-actions">
              {activeOrigin !== 'real' && <OriginPill origin={activeOrigin} />}
              <span className="viz-chip">
                <i style={{ background: STATUS_TONE.good }} />
                Disponível <b>{moneyWithCents(availableGrossCents)}</b>
              </span>
              <span className="viz-chip">
                <i style={{ background: STATUS_TONE.warning }} />
                Retido <b>{moneyWithCents(balanceTotals.retido_centavos)}</b>
              </span>
            </div>
          )}
        </header>
      )}

      {origins.length > 1 && (
        <div className={`card ${styles.originBar}`} role="region" aria-label="Separação por origem">
          <div className="viz-segment" role="group" aria-label="Origem dos valores">
            {origins.map((origin) => (
              <button
                key={origin}
                type="button"
                aria-pressed={activeOrigin === origin}
                onClick={() => setOriginChoice(origin)}
              >
                {ORIGIN_LABEL[origin]}
              </button>
            ))}
          </div>
          <span className="small muted">
            Valores reais, de teste e de origem indefinida nunca são somados.
          </span>
        </div>
      )}

      <div className="card">
        <div className={styles.filters}>
          <label className={`field ${styles.filterField}`}>
            Período
            <select
              aria-label="Período"
              value={period}
              onChange={(e) => {
                setPeriod(e.target.value as PeriodPreset);
                setSalesPage(1);
              }}
            >
              <option value="30d">Últimos 30 dias</option>
              <option value="this_month">Este mês</option>
              <option value="last_month">Mês passado</option>
              <option value="all">Todo o período</option>
              <option value="custom">Personalizado</option>
            </select>
          </label>

          {period === 'custom' && (
            <>
              <DateFilter
                label="De"
                value={customDe}
                max={customAte || undefined}
                onChange={(v) => {
                  setCustomDe(v);
                  setSalesPage(1);
                }}
              />
              <DateFilter
                label="Até"
                value={customAte}
                min={customDe || undefined}
                onChange={(v) => {
                  setCustomAte(v);
                  setSalesPage(1);
                }}
              />
            </>
          )}

          <label className={`field ${styles.filterField}`}>
            Situação
            <select
              aria-label="Situação"
              value={situacao}
              onChange={(e) => {
                setSituacao(e.target.value as '' | SaleSituation);
                setSalesPage(1);
              }}
            >
              <option value="">Todas</option>
              <option value="enviada">Enviada</option>
              <option value="liberada">Liberada</option>
              <option value="retida">Retida</option>
              <option value="cancelada">Cancelada</option>
            </select>
          </label>

          <button
            type="button"
            className={`btn ${styles.exportBtn}`}
            disabled={!pdfReady}
            aria-busy={exportingPdf || undefined}
            onClick={() => void handleExportPdf()}
          >
            <FileDown size={16} aria-hidden />
            {exportingPdf ? 'Exportando PDF...' : 'Exportar PDF'}
          </button>
        </div>
      </div>

      {exportFeedback && (
        <Alert inline kind={exportFeedback.kind}>
          {exportFeedback.text}
        </Alert>
      )}

      {showStripeHeldWarn && (
        <Alert inline kind="warn">
          <span>
            <b>Há valor retido porque sua conta Stripe não está ativa.</b> Conclua o cadastro em{' '}
            {onGoBanking ? (
              <button type="button" className={styles.inlineLinkBtn} onClick={onGoBanking}>
                Configurações de recebimento
              </button>
            ) : (
              <a className="link-purple" href="#recebimento">Configurações de recebimento</a>
            )}{' '}
            para o valor sair no próximo repasse.
          </span>
        </Alert>
      )}

      {balanceApi.error && (
        <BlockError what="o resumo de cupons" error={balanceApi.error} onRetry={() => void balanceApi.reload()} />
      )}

      {balanceData && (
        <div className="viz-kpis">
          <KpiCard
            index={0}
            icon={Wallet}
            tone={STATUS_TONE.good}
            label="Disponível para o próximo repasse"
            value={moneyWithCents(availableGrossCents)}
            spark={earningsSeries.points.map((d) => d.centavos)}
            hint={
              activeDebt && (balanceData?.abatimento_proximo_lote ?? true)
                ? 'Saldo bruto atual · sujeito a abatimento da dívida no próximo lote'
                : 'Saldo atual · entra no próximo repasse semanal'
            }
          />
          <KpiCard
            index={1}
            icon={Hourglass}
            tone="#2f8dff"
            label={waitingLabel}
            value={waitingValue}
            hint={waitingHint}
          />
          <KpiCard
            index={2}
            icon={AlertTriangle}
            tone={STATUS_TONE.warning}
            label="Retido"
            value={moneyWithCents(balanceTotals.retido_centavos)}
            hint={
              balanceTotals.retido_centavos > 0
                ? `Saldo atual retido (${ORIGIN_LABEL[activeOrigin]}) · veja o motivo abaixo`
                : 'Nenhum valor retido'
            }
          />
          <KpiCard
            index={3}
            icon={CircleDollarSign}
            tone="#c13eff"
            label="Já enviado"
            value={moneyWithCents(balanceTotals.enviado_centavos)}
            hint={sentHint}
          />
        </div>
      )}

      <PartnershipCard {...partnership} />

      {activeDebt && (
        <Alert inline kind="warn">
          <span>
            <b>{activeDebt.title}.</b> {activeDebt.detail}
          </span>
        </Alert>
      )}

      {otherOriginDebts.map((debt) => (
        <Alert key={debt.origin} inline kind="info">
          <span>
            <b>{debt.title}.</b> {debt.detail}{' '}
            <button
              type="button"
              className={styles.inlineLinkBtn}
              onClick={() => setOriginChoice(debt.origin)}
            >
              Ver origem {debt.originLabel}
            </button>
          </span>
        </Alert>
      ))}

      {summaryQs && periodApi.error && !balanceApi.error && (
        <BlockError what="os gráficos do período" error={periodApi.error} onRetry={() => void periodApi.reload()} />
      )}

      {summaryQs && !periodData && !periodApi.error && !balanceApi.error && (
        <div className="viz-grid" role="status" aria-label="Carregando gráficos do período">
          <div className="skeleton viz-span-8" style={{ height: 240 }} />
          <div className="skeleton viz-span-4" style={{ height: 240 }} />
          <div className="skeleton viz-span-6" style={{ height: 200 }} />
          <div className="skeleton viz-span-6" style={{ height: 200 }} />
        </div>
      )}

      {periodData && (
        <div className="viz-grid">
          <VizCard
            index={1}
            className="viz-span-8"
            title={chartTitle}
            subtitle={chartSubtitle}
            icon={TrendingUp}
          >
            {earningsSeries.points.some((d) => d.centavos > 0) ? (
              <>
                <TrendChart
                  title={chartTitle}
                  labels={earningsSeries.points.map((d) => d.label)}
                  format={moneyWithCents}
                  axis={moneyAxis}
                  series={[
                    {
                      key: 'ganho',
                      label: `Ganho (${ORIGIN_LABEL[activeOrigin]})`,
                      color: '#c13eff',
                      values: earningsSeries.points.map((d) => d.centavos),
                    },
                  ]}
                />
                <details className={styles.chartTableDetails}>
                  <summary>Ver em tabela</summary>
                  <div className={styles.chartTableWrap}>
                    <table className="table">
                      <thead>
                        <tr>
                          <th>{earningsSeries.mode === 'monthly' ? 'Mês' : 'Dia'}</th>
                          <th>Vendas</th>
                          <th>Ganho ({ORIGIN_LABEL[activeOrigin]})</th>
                        </tr>
                      </thead>
                      <tbody>
                        {earningsSeries.points
                          .filter((pt) => pt.quantidade > 0 || pt.centavos > 0)
                          .map((pt) => (
                            <tr key={pt.key}>
                              <td>{pt.fullLabel}</td>
                              <td className={styles.numCell}>{pt.quantidade}</td>
                              <td className={styles.numCell}>{moneyWithCents(pt.centavos)}</td>
                            </tr>
                          ))}
                      </tbody>
                    </table>
                  </div>
                </details>
              </>
            ) : (
              <p className="small muted viz-empty">Nenhum ganho registrado no período.</p>
            )}
          </VizCard>

          <VizCard
            index={2}
            className="viz-span-4"
            title="Vendas por situação"
            subtitle={`${PERIOD_LABELS[period]} · ${ORIGIN_LABEL[activeOrigin]} (Retida inclui aguardando prazo)`}
            icon={PieChart}
          >
            {statusParts.length > 0 ? (
              <Donut
                center={String(totalSalesInOrigin)}
                sub={totalSalesInOrigin === 1 ? 'venda' : 'vendas'}
                parts={statusParts.map((part) => ({ label: part.label, value: part.value, color: part.color }))}
              />
            ) : (
              <p className="small muted viz-empty">Nenhuma venda com cupom no período.</p>
            )}
          </VizCard>

          <VizCard index={3} className="viz-span-6" title="Ganho por jogo" icon={Gamepad2}>
            <BarList
              rows={gameBars.map((g) => ({ label: g.label, value: g.value }))}
              format={moneyWithCents}
              color={SERIES[0]}
              empty="Nenhum ganho por jogo no período."
            />
          </VizCard>

          <VizCard index={4} className="viz-span-6" title="Uso do cupom" icon={Tag}>
            <div className={styles.couponKpis}>
              <KpiCard
                index={0}
                tone="#9ee3ee"
                label="Vendas com cupom"
                value={couponUses.toLocaleString('pt-BR')}
                hint={couponMeta?.code ? `Cupom ${couponMeta.code}` : 'Sem cupom ativo'}
              />
              <KpiCard
                index={1}
                tone="#9ee3ee"
                label="Sua comissão"
                value={formatCommissionPercent(couponMeta?.commission_bps)}
                hint="do valor da sessão"
              />
            </div>
            <p className="small dim" style={{ margin: 0 }}>
              Nenhum dado de quem jogou aparece aqui, só as vendas do seu cupom.
            </p>
          </VizCard>
        </div>
      )}

      <section className="card stack" aria-labelledby="vendas-cupom-titulo">
        <div className={styles.sectionHead}>
          <h2 id="vendas-cupom-titulo">Vendas com cupom</h2>
          <p className="small muted">
            Período selecionado · cada linha mostra se a comissão foi liberada, retida ou cancelada, e por quê.{multiOriginNote}
          </p>
        </div>

        {salesApi.error ? (
          <BlockError what="as vendas com cupom" error={salesApi.error} onRetry={() => void salesApi.reload()} />
        ) : (
          <>
            <DataTable
              limit={10}
              rows={salesApi.data?.itens ?? null}
              empty="Nenhuma venda com cupom encontrada."
              cols={[
                ['Data', (r) => <span className={styles.numCell}>{formatSaleDate(r.data)}</span>],
                ['Jogo', (r) => r.jogo],
                [
                  'Cupom',
                  (r) => (
                    <span className={styles.pillGroup}>
                      <span>{r.cupom}</span>
                      <OriginPill origin={r.origem} />
                    </span>
                  ),
                ],
                ['Comissão', (r) => <span className={styles.numCell}>{moneyWithCents(r.comissao_centavos)}</span>],
                [
                  'Situação',
                  (r) => {
                    const meta = SALE_STATUS_META[r.situacao] ?? { label: r.situacao, pill: '' };
                    return <span className={`pill ${meta.pill}`}>{meta.label}</span>;
                  },
                ],
                ['Motivo', (r) => <span className="muted">{r.motivo ?? '—'}</span>],
              ]}
            />
            {salesApi.data && (
              <Pager
                list={{
                  total: salesApi.data.total,
                  page: salesPage - 1,
                  pageSize: salesApi.data.limite,
                  setPage: (p) => setSalesPage(p + 1),
                  capped: false,
                }}
              />
            )}
          </>
        )}
      </section>

      <section className="card stack" aria-labelledby="repasses-cupons-titulo">
        <div className={styles.sectionHead}>
          <h2 id="repasses-cupons-titulo">Meus repasses dos cupons</h2>
          <p className="small muted">
            Histórico completo (sem filtro de período). O repasse semanal sai no dia e horário definidos pela plataforma, com vendas liberadas após o prazo.{multiOriginNote}
          </p>
        </div>

        {payoutsApi.error ? (
          <BlockError what="os repasses dos cupons" error={payoutsApi.error} onRetry={() => void payoutsApi.reload()} />
        ) : (
          <>
            <DataTable
              limit={10}
              rows={payoutsApi.data?.itens ?? null}
              empty="Nenhum repasse de cupons ainda."
              cols={[
                ['Data', (r) => <span className={styles.numCell}>{formatPayoutDate(r.data, r.tipo, dateTime, r.data_pix)}</span>],
                [
                  'Situação',
                  (r) => {
                    const isOffset = r.situacao === 'enviado' && r.abatido_centavos > 0 && !r.abatimento_compartilhado;
                    const hasReversal = Number(r.revertido_centavos || 0) > 0;
                    const pillTone = r.situacao === 'retido' ? 'amber' : isOffset ? 'cyan' : 'green';
                    const pillText = r.situacao === 'retido' ? 'Retido' : isOffset ? 'Enviado com abatimento' : 'Enviado';
                    return (
                      <span className={styles.pillGroup}>
                        <span className={`pill ${pillTone}`}>{pillText}</span>
                        {hasReversal && <span className="pill red">Com reversão</span>}
                        <OriginPill origin={r.origem} />
                      </span>
                    );
                  },
                ],
                [
                  'Lote',
                  (r) => (r.tipo === 'pix' ? 'Pix manual' : r.lote ? `Lote ${dateTime(r.lote)}` : 'Stripe'),
                ],
                [
                  'Enviado',
                  (r) => {
                    const off = payoutOffsetDisplay(r);
                    return (
                      <div className={styles.cellStack}>
                        <span className={styles.numCell}>{off.sentLabel}</span>
                        {off.sentNote && <small className="muted">{off.sentNote}</small>}
                      </div>
                    );
                  },
                ],
                [
                  'Abatido',
                  (r) => {
                    const off = payoutOffsetDisplay(r);
                    return (
                      <div className={styles.cellStack}>
                        <span className={styles.numCell}>{off.offsetLabel}</span>
                        {off.sharedLabel && <small className="muted">{off.sharedLabel}</small>}
                        {off.netLabel && <small className="dim">{off.netLabel}</small>}
                      </div>
                    );
                  },
                ],
                ['Retido', (r) => <span className={styles.numCell}>{moneyWithCents(r.retido_centavos)}</span>],
                [
                  'Revertido',
                  (r) => {
                    const rev = Number(r.revertido_centavos || 0);
                    return rev > 0 ? (
                      <div className={styles.cellStack}>
                        <span className={styles.numCell}>{moneyWithCents(rev)}</span>
                        <small className="muted">Estorno / reversão</small>
                      </div>
                    ) : (
                      <span className={styles.numCell}>—</span>
                    );
                  },
                ],
              ]}
            />
            {payoutsApi.data && (
              <Pager
                list={{
                  total: payoutsApi.data.total,
                  page: payoutsPage - 1,
                  pageSize: payoutsApi.data.limite,
                  setPage: (p) => setPayoutsPage(p + 1),
                  capped: false,
                }}
              />
            )}
          </>
        )}

        {(isDual || hasSharedOffset) && (
          <p className="small muted" style={{ margin: 0 }}>
            No perfil proprietário e streamer, o abatimento do lote é compartilhado entre aluguel e cupons e não é subtraído do valor bruto de cupons.
          </p>
        )}
        <p className="small dim" style={{ margin: 0 }}>
          Retido não é perdido: sai assim que o motivo for resolvido (por exemplo, conta Stripe ativa ou incidente decidido).
        </p>
      </section>
      <RefundSales kind="streamer" />
    </section>
  );
}
