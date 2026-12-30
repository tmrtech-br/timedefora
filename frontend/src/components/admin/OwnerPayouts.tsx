'use client';
import { useRef, useState } from 'react';
import DateFilter from '@/components/DateFilter';
import { Alert, Field, Modal } from '@/components/ui';
import AdminHeader from './AdminHeader';
import StripeReconciliation, { BatchReportButton } from './StripeReconciliation';
import { ApiError, post, safeErrorMessage } from '@/lib/api';
import { dateTime, moneyWithCents as money } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { useAuth } from '@/lib/auth';
import { DataTable, DropdownActions, useAction } from './common';
import styles from './OwnerPayouts.module.css';
import { BusyButton } from '@/components/busy/Busy';

type Payout = {
  id: string; amount_cents: number; status: string; destination_kind: string | null; destination_masked: string | null;
  destination?: Record<string, string> | null; scheduled_for: string; owner_username: string; owner_email: string;
  game: string; session_ended_at: string; reservation_code: string; last_error: string | null; platform_funded?: boolean;
  is_test?: boolean; test_payout?: boolean;
};

type ReviewOrigin = 'real' | 'coupon' | 'test' | 'check';

type SettlementReview = {
  id: string;
  reservation_id: string;
  reservation_code: string;
  owner_username: string;
  game: string;
  owner_cents: number;
  base_cents: number;
  status: string;
  version: number;
  cause: string;
  hold_reason: string;
  origin: ReviewOrigin;
  payout_status: string | null;
  can_release: boolean;
  release_block_reason: string | null;
  can_reject: boolean;
  reject_block_reason: string | null;
  session_ended_at: string | null;
  updated_at: string;
};

type ReviewDecisionRecord = {
  id: string;
  settlement_id: string;
  reservation_id: string;
  action: 'release' | 'reject';
  reason: string;
  decided_cause: string;
  origin_classification: ReviewOrigin;
  amount_cents: number;
  status_before: string;
  status_after: string;
  expected_version: number;
  resulting_version: number;
  created_at: string;
  reservation_code: string;
  owner_username: string;
  actor_username: string;
};

type DecisionAction = 'release' | 'reject';

type ActiveDecision = {
  action: DecisionAction;
  item: SettlementReview;
  idempotencyKey: string;
};

export const PAYOUT_STATUS: Record<string, string> = {
  scheduled: 'Agendado', waiting_destination: 'Sem chave Pix cadastrada', awaiting_manual: 'Aguardando pagamento',
  processing: 'Enviando', paid: 'Pago', failed: 'Falhou', cancelled: 'Cancelado (apuração mudou)',
};

const ORIGIN_LABEL: Record<ReviewOrigin, string> = {
  real: 'Pagamento real',
  coupon: 'Cupom integral',
  test: 'Teste e simulação',
  check: 'Origem a conferir',
};

const ORIGIN_TONE: Record<ReviewOrigin, string> = {
  real: 'green',
  coupon: 'purple',
  test: '',
  check: 'amber',
};

const ACCOUNT_TYPE: Record<string, string> = { checking: 'Corrente', savings: 'Poupança' };
const DEFAULT_FILTERS = { search: '', status: 'open', date_from: '', date_to: '', view: 'real' };
const REVIEW_POLL_MS = 120_000;

function makeIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `rev-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

function DestinationText({ d, kind }: { d: Record<string, string> | null | undefined; kind: string | null }) {
  if (!d) return <span className="muted">—</span>;
  if (kind === 'pix') return <span>Pix: <b>{d.pix_key}</b></span>;
  return <span>Banco {d.bank_code} · Ag. {d.branch} · Conta {d.account_number} ({ACCOUNT_TYPE[d.account_type] ?? d.account_type}) · Titular {d.holder_document}</span>;
}

/** Repasses aos proprietários: com o provedor "manual", a equipe paga pelo banco e marca como pago aqui. */
type StripeAccounts = { configured: boolean; items: { user_id: string | null; username: string; status: string; has_account: boolean; last_reminder_at: string | null }[] };
const STRIPE_STATUS: Record<string, string> = { pending: 'Pendente', restricted: 'Restrito', active: 'Ativo', no_site_account: 'Sem conta no site' };

/** Card 597 (pacote 2): só aparece com o Stripe de teste configurado e alguém na lista. */
function StripeAccountsSection() {
  const list = useApi<StripeAccounts>('/admin/stripe-accounts');
  const { me } = useAuth();
  const { run, msg, busy } = useAction();
  const [unlinking, setUnlinking] = useState<{ user_id: string; username: string } | null>(null);
  const [reason, setReason] = useState('');
  const isSuper = !!me?.roles.includes('superadmin');
  if (!list.data?.configured || !list.data.items?.length) return null;
  return <section className="card stack">
    <h2 style={{ margin: 0 }}>Cadastro no Stripe (teste)</h2>
    <p className="small muted">Só teste: o repasse continua pelo Pix para todos. “Sem conta no site”: peça ao streamer para se cadastrar com o mesmo e-mail e confirmá-lo.</p>
    {msg}
    <DataTable limit={10} rows={list.data.items} empty="Ninguém na lista de teste." cols={[
      ['Quem recebe', (r) => r.username],
      ['Situação', (r) => STRIPE_STATUS[r.status] ?? r.status],
      ['Último lembrete', (r) => r.last_reminder_at ? dateTime(r.last_reminder_at) : '—'],
      ['', (r) => isSuper && r.has_account && r.user_id
        ? <button type="button" className="btn sm" style={{ minHeight: 44 }} onClick={() => { setReason(''); setUnlinking({ user_id: r.user_id!, username: r.username }); }}>Desvincular</button> : null],
    ]} />
    {unlinking && <Modal title={`Desvincular cadastro de ${unlinking.username}`} onClose={() => setUnlinking(null)}>
      <div className="stack">
        <p className="small muted">A pessoa poderá fazer o cadastro de novo. A conta antiga continua no Stripe de teste.</p>
        <label className="stack">Motivo<textarea className="input" rows={3} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <BusyButton className="btn danger" busy={busy} busyLabel="Desvinculando…" disabled={busy || reason.trim().length < 5} onClick={() => run(async () => {
          await post(`/admin/stripe-accounts/${unlinking.user_id}/unlink`, { reason: reason.trim() });
          setUnlinking(null);
          await list.reload();
        }, 'Cadastro desvinculado.')}>Desvincular</BusyButton>
      </div>
    </Modal>}
  </section>;
}

type StripeSplit = { payment_id: string; reservation_code: string; total_cents: number; refunded_cents: number; owner_cents: number; streamer_cents: number; platform_cents: number; excess_cents: number; divergences: { transfer_id: string; amount_cents: number }[]; recoveries?: { status: string; amount_cents: number; open_cents: number }[]; owners?: { username: string; cents: number }[]; owner_username: string | null; streamer_username: string | null; hold: string | null; eligible: boolean; transfers: { offset_cents?: number;  status: string; amount_cents: number; reason: string | null }[] };
const TRANSFER_STATUS: Record<string, string> = { offset: 'Abatido de dívida', created: 'Transferido', held: 'Retido', sending: 'Enviando', failed: 'Recusado' };

/** Card 597 (pacote 3): divisão por venda do Stripe de teste. Só aparece quando há venda. */
function StripeSplitsSection() {
  const list = useApi<StripeSplit[]>('/admin/stripe-splits');
  const batches = useApi<{ id: string; has_report: boolean; slot: string; finished_at: string | null; sent: number; held: number; failed: number }[]>('/admin/stripe-batches');
  const last = batches.data?.[0];
  const { me } = useAuth();
  const { run, msg, busy } = useAction();
  const [sending, setSending] = useState<StripeSplit | null>(null);
  const [resolving, setResolving] = useState<{ sale: StripeSplit; transferId: string } | null>(null);
  const [reason, setReason] = useState('');
  const isSuper = !!me?.roles.includes('superadmin');
  if (!list.data?.length) return isSuper ? <StripeReconciliation /> : null;
  const send = (s: StripeSplit) => run(async () => {
    const { results } = await post<{ results: { status: string; reason?: string }[] }>(`/admin/stripe-splits/${s.payment_id}/transfer`, { reason: reason.trim() });
    setSending(null);
    await list.reload();
    const problem = results.find((r) => r.reason);
    if (problem) throw new Error(problem.reason);
  });
  const resolve = () => run(async () => {
    if (!resolving) return;
    await post(`/admin/stripe-splits/${resolving.sale.payment_id}/divergences/${resolving.transferId}/resolve`, { reason: reason.trim() });
    setResolving(null);
    await list.reload();
  });
  const situation = (s: StripeSplit) => [
    ...(s.recoveries ?? []).map((r) => r.status === 'debt' ? `Dívida ${money(r.amount_cents)} (falta abater ${money(r.open_cents)})` : `${r.status === 'reversed' ? 'Revertido' : 'Revertendo'} ${money(r.amount_cents)}`),
    ...(s.divergences ?? []).map((d) => `Divergência no Stripe: ${money(d.amount_cents)} (${d.transfer_id})`),
    s.excess_cents ? `Estorno após transferência: ${money(s.excess_cents)} a recuperar` : null,
    ...s.transfers.map((t) => `${TRANSFER_STATUS[t.status] ?? t.status} ${money(t.status === 'offset' ? t.offset_cents ?? 0 : t.amount_cents)}${t.status !== 'offset' && t.offset_cents ? ` (mais ${money(t.offset_cents)} abatido de dívida)` : ''}${t.reason ? ` (${t.reason})` : ''}`),
    s.hold,
  ].filter(Boolean).join(' · ') || (s.eligible ? 'Pronta para transferir' : 'Aguardando o prazo de repasse');
  return <>{isSuper && <StripeReconciliation />}<section className="card stack">
    <h2 style={{ margin: 0 }}>Divisão por venda no Stripe (teste)</h2>
    <p className="small muted">Só teste. A transferência exige prazo de repasse cumprido e conta ativa; repetir não paga duas vezes.</p>
    {last && <p className="small">Último lote semanal: {dateTime(last.slot)} · {last.sent} enviada(s), {last.held} retida(s), {last.failed} com falha{last.finished_at ? '' : ' (em andamento)'}</p>}
    {isSuper && <div className="row wrap">{batches.data?.filter((b) => b.has_report).slice(0, 4).map((b) => <BatchReportButton key={b.id} id={b.id} slot={b.slot} />)}</div>}
    {msg}
    <DataTable mobileCards="tablet" limit={10} rows={list.data} empty="Nenhuma venda." cols={[
      ['Venda', (s) => s.reservation_code],
      ['Total', (s) => money(s.total_cents - s.refunded_cents)],
      ['Proprietário', (s) => (s.owners?.length ?? 0) > 1 ? s.owners!.map((o) => `${money(o.cents)} · ${o.username}`).join(' / ') : s.owner_cents ? `${money(s.owner_cents)} · ${s.owner_username ?? '—'}` : '—'],
      ['Streamer', (s) => s.streamer_cents ? `${money(s.streamer_cents)} · ${s.streamer_username ?? 'sem conta no site'}` : '—'],
      ['Plataforma', (s) => money(s.platform_cents)],
      ['Situação', situation],
      ['Divergência', (s) => isSuper && s.divergences?.length
        ? <BusyButton shared className="btn sm" style={{ minHeight: 44 }} busy={busy} busyLabel="Conferindo…" disabled={busy} onClick={() => { setReason(''); setResolving({ sale: s, transferId: s.divergences[0].transfer_id }); }}>Dar baixa</BusyButton> : '—'],
      ['', (s) => isSuper && s.eligible && !s.hold && s.owner_cents + s.streamer_cents > 0 && (!s.transfers.length || s.transfers.some((t) => t.status !== 'created' && t.status !== 'offset'))
        ? <BusyButton shared className="btn sm" style={{ minHeight: 44 }} busy={busy} busyLabel="Transferindo…" disabled={busy} onClick={() => { setReason(''); setSending(s); }}>Transferir</BusyButton> : null],
    ]} />
    {sending && <Modal title="Transferir no Stripe (teste)?" onClose={() => setSending(null)}>
      <div className="stack">
        <p className="small muted">Venda {sending.reservation_code}: proprietário {money(sending.owner_cents)}, streamer {money(sending.streamer_cents)}.</p>
        <label className="stack">Motivo<textarea className="input" rows={3} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <BusyButton className="btn primary" style={{ minHeight: 44 }} busy={busy} busyLabel="Transferindo…" disabled={busy || reason.trim().length < 5} onClick={() => void send(sending)}>Confirmar transferência</BusyButton>
      </div>
    </Modal>}
    {resolving && <Modal title="Dar baixa na divergência?" onClose={() => setResolving(null)}>
      <div className="stack">
        <p className="small muted">Venda {resolving.sale.reservation_code}. Reverta antes a transferência {resolving.transferId} no painel do Stripe; o sistema confere na hora.</p>
        <label className="stack">Motivo<textarea className="input" rows={3} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <BusyButton className="btn primary" style={{ minHeight: 44 }} busy={busy} busyLabel="Conferindo…" disabled={busy || reason.trim().length < 5} onClick={() => void resolve()}>Confirmar baixa</BusyButton>
      </div>
    </Modal>}
  </section></>;
}

export default function OwnerPayouts() {
  const [draft, setDraft] = useState(DEFAULT_FILTERS);
  const [filters, setFilters] = useState(DEFAULT_FILTERS);
  const query = new URLSearchParams(Object.entries(filters).filter(([, value]) => value !== ''));
  const list = useApi<Payout[]>(`/admin/owner-payouts?${query}`, 30000);
  const [asked, setAsked] = useState(false);
  // Card 484: consulta pesada e de baixa urgência; há o botão "Atualizar lista" (useApi pausa com a aba oculta e não sobrepõe).
  const reviews = useApi<SettlementReview[]>('/admin/owner-payouts/review', REVIEW_POLL_MS);
  const decisions = useApi<ReviewDecisionRecord[]>('/admin/owner-payouts/review/decisions?limit=25', REVIEW_POLL_MS);
  const [paying, setPaying] = useState<Payout | null>(null);
  const [proof, setProof] = useState('');
  const [notes, setNotes] = useState('');
  const { run, msg, busy } = useAction();

  const [decision, setDecision] = useState<ActiveDecision | null>(null);
  const [decisionReason, setDecisionReason] = useState('');
  const [confirmDefinitive, setConfirmDefinitive] = useState(false);
  const [decisionError, setDecisionError] = useState<string | null>(null);
  const [reasonError, setReasonError] = useState<string | undefined>(undefined);
  const [reviewNotice, setReviewNotice] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null);
  const [decisionBusy, setDecisionBusy] = useState(false);
  const inFlightRef = useRef(false);

  const total = (list.data ?? []).filter((p) => p.status === 'awaiting_manual').reduce((s, p) => s + p.amount_cents, 0);

  function openDecision(action: DecisionAction, item: SettlementReview) {
    setReviewNotice(null);
    setDecision({ action, item, idempotencyKey: makeIdempotencyKey() });
    setDecisionReason('');
    setConfirmDefinitive(false);
    setDecisionError(null);
    setReasonError(undefined);
  }

  function closeDecision() {
    if (decisionBusy) return;
    setDecision(null);
    setDecisionReason('');
    setConfirmDefinitive(false);
    setDecisionError(null);
    setReasonError(undefined);
  }

  async function submitDecision(event: React.FormEvent) {
    event.preventDefault();
    if (!decision || inFlightRef.current) return;
    const trimmed = decisionReason.trim();
    if (!trimmed) {
      setReasonError('Informe o motivo da decisão.');
      return;
    }
    if (decision.action === 'reject' && !confirmDefinitive) {
      setDecisionError('Confirme expressamente que a rejeição é definitiva e não poderá ser reaberta.');
      return;
    }

    inFlightRef.current = true;
    setDecisionBusy(true);
    setDecisionError(null);
    setReasonError(undefined);

    try {
      const endpoint = `/admin/owner-payouts/review/${decision.item.id}/${decision.action}`;
      const payload = decision.action === 'reject'
        ? {
          reason: trimmed,
          expected_version: decision.item.version,
          expected_owner_cents: decision.item.owner_cents,
          expected_cause: decision.item.cause,
          confirm_definitive: true,
          idempotency_key: decision.idempotencyKey,
        }
        : {
          reason: trimmed,
          expected_version: decision.item.version,
          expected_owner_cents: decision.item.owner_cents,
          expected_cause: decision.item.cause,
          idempotency_key: decision.idempotencyKey,
        };

      const result = await post<{ settlement?: { status?: string } }>(endpoint, payload);
      const code = decision.item.reservation_code;
      const doneAction = decision.action;
      setDecision(null);
      setDecisionReason('');
      setConfirmDefinitive(false);
      setReviewNotice({
        kind: 'ok',
        text: doneAction === 'release'
          ? (result?.settlement?.status === 'held'
            ? `Primeira retenção da apuração ${code} liberada, mas ela continua retida por outro motivo. Confira o motivo na lista e decida de novo.`
            : `Apuração ${code} liberada para o fluxo normal de repasse (sem envio imediato de dinheiro).`)
          : `Apuração ${code} rejeitada definitivamente. O histórico foi preservado e o valor deixou de constar como pendente no portal.`,
      });
      reviews.reload();
      decisions.reload();
      list.reload();
    } catch (err) {
      const message = safeErrorMessage(err);
      if (err instanceof ApiError && err.status === 409) {
        setDecisionError(message);
        setReviewNotice({ kind: 'error', text: message });
        reviews.reload();
        decisions.reload();
        list.reload();
      } else {
        setDecisionError(message);
      }
    } finally {
      inFlightRef.current = false;
      setDecisionBusy(false);
    }
  }

  return (<div className={`stack ${styles.root}`}>
    <AdminHeader eyebrow="Financeiro" title="Repasses a proprietários" subtitle="Parte do proprietário de cada sessão concluída sem problemas." />
    <section className="card stack">
      {total > 0 && <div><span className="pill amber">A pagar neste filtro: {money(total)}</span></div>}
      <p className="small muted" style={{ margin: 0 }}>Gerados após o prazo do pagamento e pelo menos 24 horas após uma sessão concluída sem problemas. Pague pelo banco (Pix ou transferência) e marque como pago:
        o proprietário é avisado e vê o comprovante.</p>
      {msg}
      <form className={styles.filters} onSubmit={(event) => { event.preventDefault(); setAsked(true); setFilters({ ...draft, search: draft.search.trim() }); }}>
        <Field label="Buscar"><input type="search" maxLength={120} placeholder="Proprietário, jogo ou reserva" value={draft.search} onChange={(e) => setDraft({ ...draft, search: e.target.value })} /></Field>
        <Field label="Situação"><select value={draft.status} onChange={(e) => setDraft({ ...draft, status: e.target.value })}>
          <option value="open">Em aberto</option><option value="all">Todas</option>
          {Object.entries(PAYOUT_STATUS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></Field>
        <Field label="Origem"><select value={draft.view} onChange={(e) => setDraft({ ...draft, view: e.target.value })}><option value="real">Pagamentos reais</option><option value="test">Teste e simulação</option><option value="check">Origem a conferir</option></select></Field>
        <DateFilter label="Sessão a partir de" value={draft.date_from} max={draft.date_to || undefined} onChange={(date_from) => setDraft({ ...draft, date_from })} />
        <DateFilter label="Sessão até" value={draft.date_to} min={draft.date_from || undefined} onChange={(date_to) => setDraft({ ...draft, date_to })} />
        <div className="row">
          <BusyButton compact className="btn primary" type="submit" busy={asked && list.loading} busyLabel="Filtrando…">Filtrar</BusyButton>
          <button className="btn" type="button" onClick={() => { setDraft(DEFAULT_FILTERS); setFilters(DEFAULT_FILTERS); }}>Limpar filtros</button>
        </div>
      </form>
      <DataTable mobileCards="tablet" limit={10} rows={list.data} error={list.error?.message} empty="Nenhum repasse encontrado."
        cols={[['Proprietário', (p) => <span>{p.owner_username}<br /><small className="muted">{p.owner_email}</small>
          {p.is_test && <><br /><span className="pill amber">TESTE</span></>}
          {p.platform_funded && <><br /><span className="pill purple">Cupom integral (plataforma paga)</span></>}</span>],
          ['Valor', (p) => <b>{money(p.amount_cents)}</b>], ['Sessão', (p) => `${p.game} · ${p.reservation_code} · ${dateTime(p.session_ended_at)}`],
          ['Destino', (p) => <DestinationText d={p.destination} kind={p.destination_kind} />],
          ['Situação', (p) => PAYOUT_STATUS[p.status] ?? p.status],
          ['', (p) => (filters.view === 'real' || p.test_payout) && (p.status === 'awaiting_manual' || p.status === 'failed')
            ? <DropdownActions label={`Ações do repasse de ${p.owner_username}`} actions={[{ id: 'paid', label: 'Marcar como pago', execute: () => { setPaying(p); setProof(''); setNotes(''); } }]} /> : null]]} />
      {paying && <Modal title={`Repasse de ${money(paying.amount_cents)} para ${paying.owner_username}`} onClose={() => setPaying(null)}>
        <div className="stack">
          {paying.test_payout && <Alert inline kind="warn"><b>Repasse de TESTE: não envie Pix.</b> Nenhum dinheiro é movido; sem link, o comprovante fica fictício.</Alert>}
          <Alert inline kind="info"><DestinationText d={paying.destination} kind={paying.destination_kind} /></Alert>
          <Field label="Link do comprovante (opcional)" hint="https://…"><input maxLength={500} value={proof} onChange={(e) => setProof(e.target.value)} /></Field>
          <Field label="Observação (opcional)"><input maxLength={500} value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
          <div className="row">
            <BusyButton shared className="btn primary" busy={busy} busyLabel="Confirmando…" disabled={busy} onClick={() => run(async () => {
              await post(`/admin/owner-payouts/${paying.id}/mark-paid`, { proof_url: proof.trim() || null, notes });
              setPaying(null); list.reload();
            }, 'Repasse marcado como pago. O proprietário foi avisado.')}>Confirmar pagamento</BusyButton>
            <button className="btn" onClick={() => setPaying(null)}>Cancelar</button>
          </div>
        </div>
      </Modal>}
    </section>

    <StripeAccountsSection />
    <StripeSplitsSection />
    <section className="card stack" aria-labelledby="review-settlements-heading">
      <div className={styles.sectionHead}>
        <div>
          <h2 id="review-settlements-heading" style={{ margin: 0 }}>Apurações para revisão</h2>
          <p className="small muted" style={{ margin: '4px 0 0' }}>Confira o motivo antes de decidir. A liberação não confirma o pagamento nem envia dinheiro.</p>
          <p className="small muted" style={{ margin: '4px 0 0' }}>Esta revisão mostra todas as origens: o filtro Origem vale só para a lista de repasses acima.</p>
        </div>
        <button type="button" className="btn sm" onClick={() => { reviews.reload(); decisions.reload(); }}>Atualizar lista</button>
      </div>
      {reviewNotice && <Alert inline kind={reviewNotice.kind}>{reviewNotice.text}</Alert>}
      {reviews.error && (
        <Alert inline kind="error">
          <span>{safeErrorMessage(reviews.error)} <button type="button" className="btn sm" onClick={reviews.reload} style={{ marginLeft: 8 }}>Tentar novamente</button></span>
        </Alert>
      )}
      <div className={styles.reviewTable}>
        <DataTable
          mobileCards="tablet"
          limit={10}
          rows={reviews.error ? [] : reviews.data}
          empty={reviews.error ? 'Não foi possível carregar as apurações para revisão.' : 'Nenhuma apuração para revisão.'}
          cols={[
            ['Reserva', (r) => r.reservation_code],
            ['Proprietário', (r) => r.owner_username],
            ['Valor', (r) => <b>{money(r.owner_cents)}</b>],
            ['Origem', (r) => <span className={`pill ${ORIGIN_TONE[r.origin] ?? ''}`}>{ORIGIN_LABEL[r.origin] ?? r.origin}</span>],
            ['Motivo', (r) => (
              <div className={styles.reasonCell}>
                <span>{r.hold_reason}</span>
                {!r.can_release && r.release_block_reason && (
                  <small className="muted">{r.release_block_reason}</small>
                )}
              </div>
            )],
            ['Situação', (r) => <span className="pill amber">{r.status === 'held' ? 'Retida' : 'Em revisão'}</span>],
            ['Ações', (r) => (
              <div className={styles.reviewActions}>
                <button
                  type="button"
                  className="btn sm"
                  disabled={!r.can_release || decisionBusy}
                  title={r.release_block_reason ?? 'Liberar apuração para o agendamento normal'}
                  onClick={() => openDecision('release', r)}
                >
                  Liberar
                </button>
                <button
                  type="button"
                  className="btn sm"
                  disabled={!r.can_reject || decisionBusy}
                  title={r.reject_block_reason ?? 'Rejeitar apuração definitivamente'}
                  onClick={() => openDecision('reject', r)}
                >
                  Rejeitar
                </button>
              </div>
            )],
          ]}
        />
      </div>
    </section>

    <section className="card stack" aria-labelledby="review-decisions-heading">
      <h2 id="review-decisions-heading" style={{ margin: 0 }}>Histórico de decisões de revisão</h2>
      <p className="small muted" style={{ margin: 0 }}>Registro imutável de auditoria das liberações e rejeições realizadas pela equipe.</p>
      {decisions.error && (
        <Alert inline kind="error">
          <span>{safeErrorMessage(decisions.error)} <button type="button" className="btn sm" onClick={decisions.reload} style={{ marginLeft: 8 }}>Tentar novamente</button></span>
        </Alert>
      )}
      <div className={styles.reviewTable}>
        <DataTable
          mobileCards="tablet"
          limit={10}
          rows={decisions.error ? [] : decisions.data}
          empty={decisions.error ? 'Não foi possível carregar o histórico.' : 'Nenhuma decisão registrada ainda.'}
          cols={[
            ['Data', (d) => dateTime(d.created_at)],
            ['Reserva', (d) => d.reservation_code],
            ['Proprietário', (d) => d.owner_username],
            ['Valor', (d) => money(d.amount_cents)],
            ['Origem', (d) => <span className={`pill ${ORIGIN_TONE[d.origin_classification] ?? ''}`}>{ORIGIN_LABEL[d.origin_classification] ?? d.origin_classification}</span>],
            ['Decisão', (d) => <span className={`pill ${d.action === 'release' ? 'green' : 'red'}`}>{d.action === 'release' ? 'Liberada' : 'Rejeitada'}</span>],
            ['Administrador', (d) => d.actor_username],
            ['Motivo', (d) => d.reason],
          ]}
        />
      </div>
    </section>

    {decision && (
      <Modal
        compact
        title={decision.action === 'release' ? 'Liberar apuração' : 'Rejeitar apuração'}
        onClose={closeDecision}
        showCloseButton={false}
      >
        <form className="stack" onSubmit={submitDecision} noValidate>
          <p className={styles.modalSummary}>
            <b>{decision.item.reservation_code}</b> · {decision.item.owner_username} · <b>{money(decision.item.owner_cents)}</b>
            {' · '}
            <span className="muted">{ORIGIN_LABEL[decision.item.origin] ?? decision.item.origin}</span>
          </p>
          <div className={styles.impactNote}>
            {decision.action === 'release' && decision.item.origin === 'coupon' && (
              <p style={{ margin: '0 0 8px' }}><b>Cupom integral: o jogador não pagou. A plataforma custeia {money(decision.item.owner_cents)} ao proprietário, calculados sobre o preço cheio.</b></p>
            )}
            {decision.action === 'release'
              ? 'A apuração poderá seguir para o fluxo normal de repasse após as demais verificações e os prazos do pagamento e da sessão. A liberação não envia dinheiro e o valor continua pendente no portal até o pagamento.'
              : 'Rejeição definitiva: esta apuração será encerrada sem pagamento e não poderá ser reaberta. O histórico será preservado e o valor deixará de constar como pendente no portal do proprietário.'}
          </div>
          <Field label="Motivo da decisão" required error={reasonError}>
            <textarea
              rows={4}
              required
              autoFocus
              maxLength={500}
              placeholder="Descreva o motivo para a auditoria"
              value={decisionReason}
              disabled={decisionBusy}
              onChange={(e) => {
                setDecisionReason(e.target.value);
                if (reasonError && e.target.value.trim()) setReasonError(undefined);
              }}
            />
          </Field>
          {decision.action === 'reject' && (
            <label className={styles.confirmCheck}>
              <input
                type="checkbox"
                checked={confirmDefinitive}
                disabled={decisionBusy}
                onChange={(e) => {
                  setConfirmDefinitive(e.target.checked);
                  if (e.target.checked && decisionError) setDecisionError(null);
                }}
              />
              <span>Confirmo que esta rejeição é definitiva e não poderá ser reaberta.</span>
            </label>
          )}
          <p className="small muted" style={{ margin: 0 }}>
            A decisão será registrada na auditoria com o administrador, data, valor, origem e motivo.
          </p>
          {decisionError && <Alert inline kind="error">{decisionError}</Alert>}
          <div className="row">
            <BusyButton
              type="submit"
              className={`btn ${decision.action === 'release' ? 'primary' : 'danger'}`}
              busy={decisionBusy}
              busyLabel="Confirmando…"
              disabled={decisionBusy || (decision.action === 'reject' && !confirmDefinitive)}
            >
              {decision.action === 'release' ? 'Confirmar liberação' : 'Confirmar rejeição'}
            </BusyButton>
            <button type="button" className="btn" disabled={decisionBusy} onClick={closeDecision}>Cancelar</button>
          </div>
        </form>
      </Modal>
    )}
  </div>);
}
