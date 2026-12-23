'use client';
import { moneyWithCents } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { ErrorBox, Loading } from '@/components/ui';
import { DataTable } from './common';

type OwnerRates = { per_minute_cents: number; rates: { console_id: string; console_name: string; owner_username: string; rate_unit: 'minute' | 'hour' | null; rate_cents: number | null; min_minutes: number | null; max_minutes: number | null; paused: boolean | null }[] };

/** Card 503 (A20): qual preço vale, junto dos pacotes. Só leitura; a regra é a de `scheduling.resolve_package`. */
export default function PriceRule() {
  const data = useApi<OwnerRates>('/admin/packages/owner-rates');
  // sem resposta (carregando, erro ou API ainda sem a rota) a tela não afirma qual preço vale
  const known = typeof data.data?.per_minute_cents === 'number' && Array.isArray(data.data.rates) ? data.data : null;
  const general = known?.per_minute_cents ?? 0;
  return <section className="card stack" aria-labelledby="price-rule-title">
    <h2 id="price-rule-title">Qual preço vale</h2>
    {!known && (data.loading ? <Loading /> : <>
      <p className="small muted">Não foi possível conferir qual preço vale agora.</p>
      <ErrorBox error={data.error ?? null} onRetry={data.reload} />
    </>)}
    {known && <>
    <ol className="small price-rule">
      <li><b>Console de proprietário:</b> vale só o preço definido pelo proprietário (lista abaixo). Os pacotes não entram.</li>
      <li><b>Console da plataforma:</b> {general > 0
        ? <>vale o preço geral de <b>{moneyWithCents(general)} por minuto</b> (Parâmetros). Os pacotes abaixo ficam sem efeito enquanto ele for maior que zero.</>
        : 'com o preço geral por minuto em zero (Parâmetros), valem os pacotes abaixo.'}</li>
    </ol>
    <DataTable rows={known.rates} empty="Nenhum console de proprietário." cols={[
      ['Console', (r) => r.console_name], ['Proprietário', (r) => r.owner_username],
      ['Preço do proprietário', (r) => r.rate_cents == null ? 'Sem preço: não é vendido' : `${moneyWithCents(r.rate_cents)} por ${r.rate_unit === 'hour' ? 'hora' : 'minuto'}${r.paused ? ' (pausado)' : ''}`],
      ['Sessão', (r) => r.min_minutes == null ? '—' : `${r.min_minutes} a ${r.max_minutes} min`],
    ]} />
    </>}
  </section>;
}
