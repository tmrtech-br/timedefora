'use client';
import { moneyWithCents } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { useSeesMoney } from '@/lib/useSeesMoney';
import { ErrorBox, Loading } from '@/components/ui';
import { DataTable } from './common';

// sem acesso ao Financeiro a API não envia os valores, só se o preço geral está ligado
type OwnerRates = { per_minute_cents?: number; general_active?: boolean; rates: { console_id: string; console_name: string; owner_username: string; rate_unit?: 'minute' | 'hour' | null; rate_cents?: number | null; min_minutes: number | null; max_minutes: number | null; paused: boolean | null }[] };

/** Card 503 (A20): qual preço vale, junto dos pacotes. Só leitura; a regra é a de `scheduling.resolve_package`. */
export default function PriceRule() {
  const data = useApi<OwnerRates>('/admin/packages/owner-rates');
  // sem resposta (carregando, erro ou API ainda sem a rota) a tela não afirma qual preço vale
  const seesMoney = useSeesMoney();
  const answered = typeof data.data?.per_minute_cents === 'number' || typeof data.data?.general_active === 'boolean';
  const known = answered && Array.isArray(data.data?.rates) ? data.data : null;
  const general = known?.per_minute_cents ?? 0;
  const generalActive = known?.general_active ?? general > 0;
  const showPrices = seesMoney && typeof known?.per_minute_cents === 'number';
  return <section className="card stack" aria-labelledby="price-rule-title">
    <h2 id="price-rule-title">Qual preço vale</h2>
    {!known && (data.loading ? <Loading /> : <>
      <p className="small muted">Não foi possível conferir qual preço vale agora.</p>
      <ErrorBox error={data.error ?? null} onRetry={data.reload} />
    </>)}
    {known && <>
    <ol className="small price-rule">
      <li><b>Console de proprietário:</b> vale só o preço definido pelo proprietário (lista abaixo). Os pacotes não entram.</li>
      <li><b>Console da plataforma:</b> {generalActive
        ? <>vale o preço geral {showPrices ? <>de <b>{moneyWithCents(general)} por minuto</b></> : 'por minuto'} (Parâmetros). Os pacotes abaixo ficam sem efeito enquanto ele for maior que zero.</>
        : 'com o preço geral por minuto em zero (Parâmetros), valem os pacotes abaixo.'}</li>
    </ol>
    <DataTable rows={known.rates} empty="Nenhum console de proprietário." cols={[
      ['Console', (r) => r.console_name], ['Proprietário', (r) => r.owner_username],
      ...(showPrices ? [['Preço do proprietário', (r) => r.rate_cents == null ? 'Sem preço: não é vendido' : `${moneyWithCents(r.rate_cents)} por ${r.rate_unit === 'hour' ? 'hora' : 'minuto'}${r.paused ? ' (pausado)' : ''}`] as [string, (r: OwnerRates['rates'][number]) => string]] : []),
      ['Sessão', (r) => r.min_minutes == null ? '—' : `${r.min_minutes} a ${r.max_minutes} min`],
    ]} />
    </>}
  </section>;
}
