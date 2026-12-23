'use client';
import { useState } from 'react';
import {
  ArrowDownToLine, BadgeCheck, Ban, Building2, CreditCard, FlaskConical, Gavel, QrCode, RotateCcw, Send, Trash2, Trophy, UserRound, Wallet,
} from 'lucide-react';
import { Alert, Field, StatusPill } from '@/components/ui';
import AdminHeader from './AdminHeader';
import { del, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { dateTime, moneyWithCents as money } from '@/lib/format';
import { SERIES, STATUS_TONE } from './charts';
import { useAction } from './common';

type Fee = { pct: number; fixed: number; days: number };
type Provider = { name: string; pix: Fee; card: Fee; payout: string; split: string; notes: string };
type Ledger = { gross_cents: number; gateway_fee_cents: number; refunds_cents: number; chargeback_cents: number; net_received_cents: number;
  owner_due_cents: number; owner_paid_cents: number; owner_pending_cents: number; platform_cents: number; company_transferred_cents: number;
  company_pending_cents: number; approved: boolean };
type Event = { type: string; at: string; amount_cents: number; fee_cents?: number; label: string;
  api: { method: string; path: string; request: unknown; response: unknown } };
type Sim = { id: string; provider: string; provider_name: string; method: 'pix' | 'card'; amount_cents: number; owner_share_bps: number;
  status: string; events: Event[]; created_at: string; ledger: Ledger };

const STATUS: Record<string, string> = { pending: 'aguardando pagamento', approved: 'aprovado', rejected: 'recusado', refunded: 'estornado',
  partially_refunded: 'estorno parcial', charged_back: 'contestado' };
const TONE: Record<string, string> = { pending: 'amber', approved: 'green', rejected: 'red', refunded: 'purple', partially_refunded: 'purple', charged_back: 'red' };
const EVENT_ICON: Record<string, typeof QrCode> = { created: QrCode, approved: BadgeCheck, rejected: Ban, refund: RotateCcw, chargeback: Gavel,
  owner_payout: UserRound, company_transfer: Building2 };
const feeText = (f: Fee) => [f.pct ? `${(f.pct / 100).toLocaleString('pt-BR')}%` : '', f.fixed ? money(f.fixed) : ''].filter(Boolean).join(' + ') || 'grátis';
const estimate = (f: Fee, cents: number) => Math.round(cents * f.pct / 10000) + f.fixed;

export default function PaymentLab() {
  const prov = useApi<{ providers: Record<string, Provider>; recommended: string; disclaimer: string }>('/admin/payment-lab/providers');
  const sims = useApi<Sim[]>('/admin/payment-lab/simulations');
  const [form, setForm] = useState({ provider: 'mercadopago', method: 'pix' as 'pix' | 'card', amount: '30,00' });
  const [open, setOpen] = useState<string | null>(null);
  const [refund, setRefund] = useState('');
  const { run, msg, busy } = useAction();
  const cents = Math.round(Number(form.amount.replace(/\./g, '').replace(',', '.')) * 100) || 0;
  const providers = prov.data?.providers ?? {};
  const selected = sims.data?.find((s) => s.id === open) ?? sims.data?.[0] ?? null;
  const remaining = selected ? selected.ledger.gross_cents - selected.ledger.refunds_cents - selected.ledger.chargeback_cents : 0;

  async function act(sim: Sim, action: string, amount?: number) {
    await run(async () => { await post(`/admin/payment-lab/simulations/${sim.id}/actions`, { action, amount_cents: amount }); await sims.reload(); setOpen(sim.id); });
  }

  return (
    <div className="stack">
      <AdminHeader eyebrow="Financeiro" title="Simulador de pagamentos" subtitle="Laboratório isolado: simula Pix e cartão com cada credenciadora, estornos, contestação, repasse ao proprietário e transferência para a conta da empresa. Nenhuma venda real é afetada." />
      {msg}
      {prov.data && <Alert inline kind="info">{prov.data.disclaimer}</Alert>}

      <section className="lab-compare" aria-label="Comparativo de credenciadoras">
        {Object.entries(providers).map(([id, p], i) => {
          const best = id === prov.data?.recommended;
          return <article key={id} className={`lab-provider${best ? ' best' : ''}${form.provider === id ? ' on' : ''}`} style={{ '--i': i } as React.CSSProperties}
            onClick={() => setForm({ ...form, provider: id })}>
            <header><h3>{p.name}</h3>{best && <span className="pill green"><Trophy size={13} aria-hidden />Recomendada</span>}</header>
            <dl>
              <div><dt><QrCode size={14} aria-hidden />Pix</dt><dd>{feeText(p.pix)}</dd></div>
              <div><dt><CreditCard size={14} aria-hidden />Cartão</dt><dd>{feeText(p.card)} · D+{p.card.days}</dd></div>
              <div><dt><Send size={14} aria-hidden />Repasse</dt><dd>{p.payout}</dd></div>
              <div><dt><Wallet size={14} aria-hidden />Split</dt><dd>{p.split}</dd></div>
            </dl>
            {cents > 0 && <p className="lab-provider-fee">Em {money(cents)}: Pix {money(estimate(p.pix, cents))} · cartão {money(estimate(p.card, cents))}</p>}
            <p className="small muted">{p.notes}</p>
          </article>;
        })}
      </section>

      <form className="viz-filterbar" onSubmit={(e) => { e.preventDefault(); void run(async () => {
        const created = await post<Sim>('/admin/payment-lab/simulations', { provider: form.provider, method: form.method, amount_cents: cents });
        await sims.reload(); setOpen(created.id);
      }, 'Cobrança simulada criada.'); }}>
        <Field label="Credenciadora"><select value={form.provider} onChange={(e) => setForm({ ...form, provider: e.target.value })}>
          {Object.entries(providers).map(([id, p]) => <option key={id} value={id}>{p.name}</option>)}</select></Field>
        <Field label="Meio"><select value={form.method} onChange={(e) => setForm({ ...form, method: e.target.value as 'pix' | 'card' })}>
          <option value="pix">Pix</option><option value="card">Cartão de crédito</option></select></Field>
        <Field label="Valor da sessão (R$)"><input inputMode="decimal" maxLength={10} value={form.amount} onChange={(e) => setForm({ ...form, amount: e.target.value.replace(/[^\d.,]/g, '') })} /></Field>
        <button className="btn primary" disabled={busy || cents < 100}><FlaskConical size={16} aria-hidden />Simular cobrança</button>
        {!!sims.data?.length && <button type="button" className="btn" disabled={busy} onClick={() => run(async () => { await del('/admin/payment-lab/simulations'); setOpen(null); await sims.reload(); }, 'Simulações apagadas.')}>
          <Trash2 size={16} aria-hidden />Limpar</button>}
      </form>

      <div className="lab-grid">
        <section className="card lab-list"><h2>Simulações</h2>
          {!sims.data?.length && <p className="small muted">Nenhuma simulação ainda. Crie uma cobrança acima.</p>}
          <ul>{sims.data?.map((s) => <li key={s.id}><button type="button" className={selected?.id === s.id ? 'on' : ''} onClick={() => setOpen(s.id)}>
            {s.method === 'pix' ? <QrCode size={16} aria-hidden /> : <CreditCard size={16} aria-hidden />}
            <span><b>{money(s.amount_cents)}</b><small>{s.provider_name} · {dateTime(s.created_at)}</small></span>
            <StatusPill status={s.status} map={STATUS} tone={TONE[s.status]} /></button></li>)}</ul>
        </section>

        {selected && <section className="card lab-detail" key={selected.id}>
          <div className="spread"><h2 style={{ margin: 0 }}>{selected.provider_name} · {selected.method === 'pix' ? 'Pix' : 'Cartão'} · {money(selected.amount_cents)}</h2>
            <StatusPill status={selected.status} map={STATUS} tone={TONE[selected.status]} /></div>

          <div className="lab-flow" aria-label="Fluxo do dinheiro">
            {[
              { label: 'Jogador pagou', value: selected.ledger.gross_cents, color: SERIES[3] },
              { label: 'Taxa da credenciadora', value: -selected.ledger.gateway_fee_cents, color: STATUS_TONE.warning },
              { label: 'Estornos e contestações', value: -(selected.ledger.refunds_cents + selected.ledger.chargeback_cents), color: STATUS_TONE.critical },
              { label: `Proprietário (${selected.owner_share_bps / 100}%)`, value: selected.ledger.owner_due_cents, color: SERIES[1],
                sub: `pago ${money(selected.ledger.owner_paid_cents)}` },
              { label: 'Plataforma (líquido)', value: selected.ledger.platform_cents, color: SERIES[0],
                sub: `na conta da empresa ${money(selected.ledger.company_transferred_cents)}` },
            ].map((x, i) => <div key={x.label} className="lab-flow-step" style={{ '--i': i, '--tone': x.color } as React.CSSProperties}>
              <small>{x.label}</small><b>{money(x.value)}</b>{x.sub && <em>{x.sub}</em>}</div>)}
          </div>

          <div className="row lab-actions">
            <button className="btn primary sm" disabled={busy || selected.status !== 'pending'} onClick={() => act(selected, 'approve')}><BadgeCheck size={15} aria-hidden />Aprovar pagamento</button>
            <button className="btn sm" disabled={busy || selected.status !== 'pending'} onClick={() => act(selected, 'reject')}><Ban size={15} aria-hidden />Recusar</button>
            <input className="btn sm lab-refund" inputMode="decimal" placeholder="Estorno parcial R$" value={refund} onChange={(e) => setRefund(e.target.value.replace(/[^\d.,]/g, ''))} aria-label="Valor do estorno" />
            <button className="btn sm" disabled={busy || remaining <= 0} onClick={() => act(selected, 'refund', refund ? Math.round(Number(refund.replace(',', '.')) * 100) : undefined)}>
              <RotateCcw size={15} aria-hidden />{refund ? 'Estornar valor' : 'Estorno total'}</button>
            <button className="btn sm danger" disabled={busy || remaining <= 0} onClick={() => act(selected, 'chargeback')}><Gavel size={15} aria-hidden />Contestação</button>
            <button className="btn sm" disabled={busy || selected.ledger.owner_pending_cents <= 0} onClick={() => act(selected, 'payout')}><Send size={15} aria-hidden />Repassar ao proprietário</button>
            <button className="btn sm" disabled={busy || selected.ledger.company_pending_cents <= 0} onClick={() => act(selected, 'transfer')}><ArrowDownToLine size={15} aria-hidden />Transferir para a empresa</button>
          </div>
          {selected.ledger.owner_pending_cents < 0 && <Alert inline kind="warn">Repasse pago acima do devido após estorno/contestação: {money(-selected.ledger.owner_pending_cents)} será compensado em repasses futuros do proprietário.</Alert>}

          <ol className="lab-timeline">{selected.events.map((e, i) => {
            const Icon = EVENT_ICON[e.type] ?? FlaskConical;
            return <li key={i} style={{ '--i': i } as React.CSSProperties}>
              <span className={`lab-dot ${e.type}`}><Icon size={15} aria-hidden /></span>
              <div><b>{e.label}</b><small>{dateTime(e.at)}</small>
                <details><summary><code>{e.api.method} {e.api.path}</code></summary>
                  <pre>{JSON.stringify({ requisição: e.api.request, resposta: e.api.response }, null, 2)}</pre></details></div>
            </li>;
          })}</ol>
        </section>}
      </div>
    </div>
  );
}
