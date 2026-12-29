'use client';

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
import type { StripeView } from '@/components/StripeOnboarding';
import { Alert, BlockError, Skeleton } from '@/components/ui';
import { dateTime, moneyWithCents } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { downloadReportPdf } from '@/lib/reportPdf';
import {
  availableOrigins,
  buildDailySeries,
  buildStreamerPdfTables,
  formatCommissionPercent,
  groupByGame,
  groupByStatus,
  hasAnyHeldForStripeWarning,
  ORIGIN_LABEL,
  payoutOffsetDisplay,
  pickDefaultOrigin,
  resolvePeriodDates,
  SALE_STATUS_META,
} from '@/lib/streamerPortal.mjs';
import type {
  OriginKey,
  PeriodPreset,
  SaleSituation,
  StreamerPayoutsPage,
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

const shortBrDate = (iso: string) => (iso ? iso.split('-').reverse().slice(0, 2).join('/') : '');

const EMPTY_TOTALS = {
  disponivel_centavos: 0,
  aguardando_7_dias_centavos: 0,
  aguardando_24_horas_centavos: 0,
  retido_centavos: 0,
  enviado_centavos: 0,
};

function OriginPill({ origin }: { origin: OriginKey }) {
  if (origin === 'teste') return <span className="pill amber">TESTE</span>;
  if (origin === 'indefinida') return <span className="pill">INDEFINIDA</span>;
  return null;
}

/**
 * Card 597 (S4): Dashboard de cupons do streamer (herói, filtros, 4 KPIs, 4 gráficos, vendas paginadas e repasses).
 * Real, teste e origem indefinida nunca são somados.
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

  const summaryApi = useApi<StreamerSummary>(`/streamer/summary${summaryQs}`, 60000);
  const salesApi = useApi<StreamerSalesPage>(`/streamer/sales${salesQs}`, 60000);
  const payoutsApi = useApi<StreamerPayoutsPage>(`/streamer/payouts?pagina=${payoutsPage}`, 60000);
  const stripeApi = useApi<StripeView>('/me/stripe-account');

  const termsBlocked = [summaryApi.error, salesApi.error, payoutsApi.error].some(
    (err) => err?.code === 'streamer_terms_required',
  );
  const noHistoryBlocked = [summaryApi.error, salesApi.error, payoutsApi.error].some(
    (err) => err?.code === 'streamer_no_history',
  );

  const origins = useMemo(() => availableOrigins(summaryApi.data), [summaryApi.data]);
  const activeOrigin = useMemo(
    () => pickDefaultOrigin(summaryApi.data, originChoice),
    [summaryApi.data, originChoice],
  );

  const totals = summaryApi.data?.totais?.[activeOrigin] ?? EMPTY_TOTALS;
  const dailySeries = useMemo(
    () => buildDailySeries(summaryApi.data?.por_dia, activeOrigin, de, ate),
    [summaryApi.data?.por_dia, activeOrigin, de, ate],
  );
  const statusParts = useMemo(
    () => groupByStatus(summaryApi.data?.por_situacao, activeOrigin),
    [summaryApi.data?.por_situacao, activeOrigin],
  );
  const gameBars = useMemo(
    () => groupByGame(summaryApi.data?.por_jogo, activeOrigin),
    [summaryApi.data?.por_jogo, activeOrigin],
  );

  const totalSalesInOrigin = useMemo(
    () => statusParts.reduce((acc, item) => acc + item.value, 0),
    [statusParts],
  );
  const heldCount = statusParts.find((item) => item.key === 'retida')?.value ?? 0;
  const couponUses = summaryApi.data?.cupom
    ? summaryApi.data.cupom.usos[activeOrigin] ?? 0
    : totalSalesInOrigin;

  const showStripeHeldWarn = hasAnyHeldForStripeWarning(summaryApi.data, stripeApi.data);
  const hasSharedOffset = Boolean(payoutsApi.data?.itens?.some((row) => row.abatimento_compartilhado));

  const periodSubtitle = de && ate
    ? `${shortBrDate(de)} a ${shortBrDate(ate)} · ${PERIOD_LABELS[period].toLowerCase()}`
    : PERIOD_LABELS[period];

  const waitingOnly24h = totals.aguardando_7_dias_centavos === 0 && totals.aguardando_24_horas_centavos > 0;
  const waitingLabel = waitingOnly24h ? 'Aguardando 24 horas' : 'Aguardando 7 dias';
  const waitingValue = waitingOnly24h
    ? moneyWithCents(totals.aguardando_24_horas_centavos)
    : moneyWithCents(totals.aguardando_7_dias_centavos);
  const waitingHint = waitingOnly24h
    ? 'Libera 24 h após a sessão'
    : totals.aguardando_24_horas_centavos > 0
      ? `+ ${moneyWithCents(totals.aguardando_24_horas_centavos)} aguardando 24 h`
      : 'Libera dia a dia';

  function handleExportPdf() {
    if (!summaryApi.data) return;
    const couponCode = summaryApi.data.cupom?.code ? ` · Cupom ${summaryApi.data.cupom.code}` : '';
    const subtitle = `Período: ${periodSubtitle}${couponCode}`;
    const tables = buildStreamerPdfTables(
      summaryApi.data,
      salesApi.data?.itens ?? [],
      payoutsApi.data?.itens ?? [],
      dateTime,
    );
    const suffix = de && ate ? `${de}-${ate}` : 'historico';
    downloadReportPdf('Relatório de cupons do streamer', subtitle, tables, `relatorio-cupons-${suffix}.pdf`);
  }

  if (termsBlocked) {
    return (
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
    );
  }

  if (noHistoryBlocked) {
    return (
      <Alert inline kind="info">
        Não há histórico disponível para este cadastro de streamer.
      </Alert>
    );
  }

  const loadingSummary = !summaryApi.data && !summaryApi.error;

  return (
    <section className="stack" id="resumo-cupons" aria-label="Resumo de cupons">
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
              {summaryApi.data?.cupom?.code
                ? `Meu cupom ${summaryApi.data.cupom.code}`
                : streamerName
                  ? `Streamer · ${streamerName}`
                  : 'Meus cupons'}
            </span>
            <h1>Resumo de cupons</h1>
            <p>Ganhos das sessões em que o seu cupom foi usado · {periodSubtitle}</p>
          </div>
          <div className="viz-hero-actions">
            {activeOrigin !== 'real' && <OriginPill origin={activeOrigin} />}
            <span className="viz-chip">
              <i style={{ background: STATUS_TONE.good }} />
              Disponível <b>{moneyWithCents(totals.disponivel_centavos)}</b>
            </span>
            <span className="viz-chip">
              <i style={{ background: STATUS_TONE.warning }} />
              Retido <b>{moneyWithCents(totals.retido_centavos)}</b>
            </span>
          </div>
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
            disabled={!summaryApi.data}
            onClick={handleExportPdf}
          >
            <FileDown size={16} aria-hidden />
            Exportar PDF
          </button>
        </div>
      </div>

      {showStripeHeldWarn && (
        <Alert inline kind="warn">
          <span>
            <b>Há valor retido porque sua conta Stripe não está ativa.</b> Conclua o cadastro em{' '}
            {onGoBanking ? (
              <button type="button" className={styles.inlineLinkBtn} onClick={onGoBanking}>
                Configurações bancárias
              </button>
            ) : (
              <a className="link-purple" href="#recebimento">Configurações bancárias</a>
            )}{' '}
            para o valor sair no próximo repasse.
          </span>
        </Alert>
      )}

      {summaryApi.error && (
        <BlockError what="o resumo de cupons" error={summaryApi.error} onRetry={() => void summaryApi.reload()} />
      )}

      {summaryApi.data && (
        <>
          <div className="viz-kpis">
            <KpiCard
              index={0}
              icon={Wallet}
              tone={STATUS_TONE.good}
              label="Disponível para o próximo repasse"
              value={moneyWithCents(totals.disponivel_centavos)}
              spark={dailySeries.map((d) => d.centavos)}
              hint="Entra no próximo repasse semanal"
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
              value={moneyWithCents(totals.retido_centavos)}
              hint={heldCount > 0 ? `${heldCount} ${heldCount === 1 ? 'venda' : 'vendas'}, veja o motivo abaixo` : 'Nenhum valor retido'}
            />
            <KpiCard
              index={3}
              icon={CircleDollarSign}
              tone="#c13eff"
              label="Já enviado"
              value={moneyWithCents(totals.enviado_centavos)}
              hint={period === 'all' ? 'Desde o início' : PERIOD_LABELS[period]}
            />
          </div>

          <div className="viz-grid">
            <VizCard
              index={1}
              className="viz-span-8"
              title="Meu ganho por dia"
              subtitle={`${PERIOD_LABELS[period]} · toque ou passe o mouse para ver cada dia`}
              icon={TrendingUp}
            >
              {dailySeries.some((d) => d.centavos > 0) ? (
                <TrendChart
                  title="Meu ganho por dia"
                  labels={dailySeries.map((d) => shortBrDate(d.day))}
                  format={moneyWithCents}
                  axis={moneyAxis}
                  series={[
                    {
                      key: 'ganho',
                      label: `Ganho (${ORIGIN_LABEL[activeOrigin]})`,
                      color: '#c13eff',
                      values: dailySeries.map((d) => d.centavos),
                    },
                  ]}
                />
              ) : (
                <p className="small muted viz-empty">Nenhum ganho registrado no período.</p>
              )}
            </VizCard>

            <VizCard index={2} className="viz-span-4" title="Vendas por situação" icon={PieChart}>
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
                  hint={summaryApi.data.cupom?.code ? `Cupom ${summaryApi.data.cupom.code}` : 'Sem cupom ativo'}
                />
                <KpiCard
                  index={1}
                  tone="#9ee3ee"
                  label="Sua comissão"
                  value={formatCommissionPercent(summaryApi.data.cupom?.commission_bps)}
                  hint="do valor da sessão"
                />
              </div>
              <p className="small dim" style={{ margin: 0 }}>
                Nenhum dado de quem jogou aparece aqui, só as vendas do seu cupom.
              </p>
            </VizCard>
          </div>
        </>
      )}

      <section className="card stack" aria-labelledby="vendas-cupom-titulo">
        <div className={styles.sectionHead}>
          <h2 id="vendas-cupom-titulo">Vendas com cupom</h2>
          <p className="small muted">Cada linha mostra se a comissão foi liberada, retida ou cancelada, e por quê.</p>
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
                ['Data', (r) => <span className={styles.numCell}>{dateTime(r.data)}</span>],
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
            O repasse semanal sai no dia e horário definidos pela plataforma, com vendas liberadas após o prazo.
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
                ['Data', (r) => <span className={styles.numCell}>{dateTime(r.data)}</span>],
                [
                  'Situação',
                  (r) => {
                    const isOffset = r.situacao === 'enviado' && r.abatido_centavos > 0 && !r.abatimento_compartilhado;
                    const pillTone = r.situacao === 'retido' ? 'amber' : isOffset ? 'cyan' : 'green';
                    const pillText = r.situacao === 'retido' ? 'Retido' : isOffset ? 'Enviado com abatimento' : 'Enviado';
                    return (
                      <span className={styles.pillGroup}>
                        <span className={`pill ${pillTone}`}>{pillText}</span>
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
    </section>
  );
}
