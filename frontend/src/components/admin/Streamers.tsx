'use client';
import { useEffect, useId, useRef, useState } from 'react';
import { useSearchParams } from 'next/navigation';
import DateFilter from '@/components/DateFilter';
import { Alert, Field, Modal, Switch } from '@/components/ui';
import { ApiError, del, patch, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { dateTime, moneyWithCents as money } from '@/lib/format';
import { maskPix, PIX_TYPES, pixApiType, pixError, pixKeyValue, pixTypeFromApi, type PixType } from '@/lib/pix';
import AdminHeader from './AdminHeader';
import ConsoleCheckModal from './ConsoleCheckModal';
import StreamerApplications, { type Application } from './StreamerApplications';
import StreamerSales from './StreamerSales';
import styles from './Streamers.module.css';
import { AUDIENCES, labelOf, maskWhatsapp } from '@/lib/streamerApplication';
import { useNewCoupon } from './Coupons';
import { DataTable, DropdownActions, MultiSelect, need, nowLocalInput, useAction, useAsk, useConfirm } from './common';
import { BusyButton } from '@/components/busy/Busy';

const PLATFORMS = [
  { value: 'twitch', label: 'Twitch' }, { value: 'youtube', label: 'YouTube' }, { value: 'kick', label: 'Kick' },
  { value: 'instagram', label: 'Instagram' }, { value: 'tiktok', label: 'TikTok' }, { value: 'facebook', label: 'Facebook' },
  { value: 'other', label: 'Outra' },
];
const platformNames = (codes: string[]) => codes.map((c) => PLATFORMS.find((p) => p.value === c)?.label ?? c).join(', ');
const COUPON_STATES: Record<string, [string, string]> = {
  active: ['Ativado', 'green'], scheduled: ['Agendado', 'cyan'], expired: ['Vencido', 'amber'], exhausted: ['Esgotado', 'red'], disabled: ['Desativado', ''],
};
/** Cupom ativo de streamer pausado ou arquivado não é aceito no checkout. */
const couponStatus = (s: Streamer): [string, string] => !s.coupon_state ? ['Sem cupom', '']
  : s.status !== 'active' && (s.coupon_state === 'active' || s.coupon_state === 'scheduled') ? ['Suspenso', 'amber']
  : COUPON_STATES[s.coupon_state] ?? [s.coupon_state, ''];
const STATUS: Record<string, [string, string]> = { active: ['Ativo', 'green'], paused: ['Pausado', 'amber'], archived: ['Arquivado', ''] };
const COMMISSION_STATUS: Record<string, string> = { held: 'Retida', eligible: 'Liberada', cancelled: 'Sem comissão', paid: 'Paga', rejected: 'Rejeitada', expired: 'Expirada' };
const ARTS: [string, string][] = [
  ['rodape', 'Rodapé 1920×150'], ['tela-cheia', 'Tela cheia 1920×1080'], ['banner-canal', 'Banner 2560×1440'],
  ['vertical', 'Vertical 1080×1920'], ['quadrado', 'Quadrado 1080×1080'], ['pacote', 'Todas (ZIP)'],
];

type Streamer = {
  id: string; name: string; platforms: string[]; commission_bps: number; status: 'active' | 'paused' | 'archived';
  pix_key_type: string | null; pix_updated_at: string | null; destination_masked: string | null; contact: string; channel_url: string; notes: string;
  started_on: string | null; email: string | null; user_id?: string | null; owner_user_id: string | null; email_sent: boolean; email_sent_at: string | null;
  has_active_coupon: boolean; coupon_code: string | null; coupon_state: string | null; coupons_used: number; coupons_available: number | null;
  receivable_cents: number; available_cents: number; pending_cents: number; blocked_cents: number; held_cents: number; paid_cents: number;
  test_available_cents?: number; test_pending_cents?: number; test_held_cents?: number; test_paid_cents?: number;
  owner_match_reasons?: string[]; owner_match_labels?: string[];
  owner_interest_at?: string | null; invite_same_email?: boolean; owner_authorized?: boolean; payout_blocked?: boolean; access?: 'linked' | 'invited' | 'expired' | 'none'; linked_username?: string | null; invite_expires_at?: string | null;
};
type Listing = { items: Streamer[]; totals: Record<'receivable_cents' | 'available_cents' | 'pending_cents' | 'blocked_cents' | 'held_cents' | 'paid_cents' | 'coupons_used', number> };
type Detail = Streamer & {
  pix_key: string | null; email_sent_by_username: string | null; test_payout?: boolean; test_mixed?: boolean;
  application?: { audience: string; message: string; created_at: string; terms_version: string; terms_accepted_at: string; email_confirmed_at: string | null } | null;
  coupons: { id: string; code: string; active: boolean; state: string; used: number; max_redemptions: number | null }[];
  redemptions: { id: string; created_at: string; redemption_status: string; coupon_code: string; reservation_code: string; game: string;
    price_cents: number; total_cents: number; commission_cents: number | null; commission_status: string | null; hold_reason: string | null }[];
  payouts: { id: string; amount_cents: number; paid_on: string; destination_masked: string; proof_url: string | null; notes: string; paid_by_username: string; created_at: string; is_test?: boolean }[];
};
type Expired = { can_restore: boolean; total_cents: number; test_total_cents: number; items: { id: string; streamer_name: string; reservation_code: string; amount_cents: number; expired_at: string; is_test: boolean }[] };
type Held = { id: string; streamer_id: string; streamer_name: string; reservation_code: string; game: string; amount_cents: number; hold_reason: string | null; version: number };
type Account = { id: string; username: string; email: string };
type OwnerConsole = { id: string; owner_user_id?: string | null; owner_active?: boolean };

/** Conta que recebe `owner_authorized`: a vinculada (`user_id`), se o e-mail não mudou; senão a do e-mail informado. */
export function resolveStreamerTargetUserId(
  editing: Pick<Streamer, 'user_id' | 'email'> | null,
  emailInput: string,
  accounts: Account[] | null | undefined,
): string | null {
  const typedEmail = emailInput.trim().toLowerCase();
  const savedEmail = (editing?.email ?? '').trim().toLowerCase();
  if (editing?.user_id && typedEmail === savedEmail) return editing.user_id;
  if (!typedEmail || !Array.isArray(accounts)) return null;
  return accounts.find((a) => (a.email ?? '').trim().toLowerCase() === typedEmail)?.id ?? null;
}

export function accountHasActiveConsole(
  userId: string | null | undefined,
  consoles: OwnerConsole[] | null | undefined,
): boolean {
  if (!userId || !Array.isArray(consoles)) return false;
  return consoles.some((c) => c.owner_user_id === userId && c.owner_active !== false);
}

/** Card 601: cadastro de candidatura só é convidado depois de ter comissão e cupom. */
const awaitingSetup = (s: Streamer) => Boolean(s.invite_same_email) && s.access !== 'linked' && (!s.commission_bps || !s.has_active_coupon);
const accessLabel = (s: Streamer): [string, string] => s.access === 'linked' ? [`Vinculado a @${s.linked_username}`, 'green']
  : awaitingSetup(s) ? ['Aguardando comissão e cupom', 'amber']
  : s.access === 'invited' ? ['Convidado', 'cyan'] : s.access === 'expired' ? ['Convite vencido', 'amber'] : ['Sem convite', ''];
const day = (iso: string) => iso.slice(0, 10).split('-').reverse().join('/');
const percent = (bps: number) => `${(bps / 100).toLocaleString('pt-BR')}%`;
const newKey = () => (typeof crypto?.randomUUID === 'function' ? crypto.randomUUID() : `stm-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`);
const couponsUsage = (s: Streamer) => `${s.coupons_used} / ${s.coupons_available ?? '∞'}`;

const EMPTY = { name: '', platforms: [] as string[], commission: '10', pix_type: '' as PixType | '', pix_key: '', email: '', contact: '', channel_url: '', started_on: '', status: 'active', owner_user_id: '', notes: '', owner_authorized: false };
type Form = typeof EMPTY;

const formOf = (s: Streamer): Form => ({
  name: s.name, platforms: s.platforms, commission: String(s.commission_bps / 100).replace('.', ','), pix_type: pixTypeFromApi(s.pix_key_type), pix_key: '',
  email: s.email ?? '', contact: s.contact, channel_url: s.channel_url, started_on: s.started_on ?? '', status: s.status, owner_user_id: s.owner_user_id ?? '', notes: s.notes, owner_authorized: Boolean(s.owner_authorized),
});

function payload(f: Form, editing: Streamer | null, keepPix: boolean, alreadyOwner = false) {
  need(f.name.trim().length >= 2, 'Informe o nome (2 a 60 caracteres).');
  need(f.platforms.length, 'Escolha ao menos uma plataforma.');
  const commission = Number(f.commission.replace(',', '.'));
  need(f.commission.trim() && Number.isFinite(commission) && commission >= 0 && commission <= 100, 'Comissão: um percentual de 0 a 100.');
  // chave salva e não alterada: nada de Pix vai no envio, e o servidor mantém a atual
  const sendPix = !keepPix && Boolean(f.pix_type || f.pix_key.trim());
  if (sendPix) {
    need(f.pix_type, 'Escolha o tipo da chave Pix.');
    need(f.pix_key.trim(), 'Informe a chave Pix do tipo escolhido.');
    const problem = pixError(f.pix_type, f.pix_key);
    need(!problem, problem ?? '');
  }
  // Conta que já tem console trava o interruptor só visualmente ("já é proprietário"), sem conceder permissão nova.
  const effectiveOwnerAuthorized = alreadyOwner ? Boolean(editing?.owner_authorized) : f.owner_authorized;
  return {
    name: f.name.trim(), platforms: f.platforms, commission_bps: Math.round(commission * 100), email: f.email.trim() || null,
    contact: f.contact.trim(), channel_url: f.channel_url.trim(), started_on: f.started_on || null, notes: f.notes.trim(),
    owner_user_id: f.owner_user_id || null,
    // API antiga recusa campo desconhecido: só vai quando ela já devolve o acesso, ou quando a pessoa mexeu.
    ...((editing?.access !== undefined || effectiveOwnerAuthorized !== Boolean(editing?.owner_authorized)) && { owner_authorized: effectiveOwnerAuthorized }),
    // arquivado continua arquivado até a pessoa escolher outra situação
    ...((!editing || f.status !== editing.status) && { status: f.status }),
    ...(sendPix && f.pix_type && { pix_key_type: pixApiType(f.pix_type), pix_key: pixKeyValue(f.pix_type, f.pix_key) }),
  };
}

export function StreamerForm({ editing, accounts, hasAccess, onSaved, onClose }: {
  hasAccess: boolean; editing: Streamer | null; accounts: Account[] | null; onSaved: (row: Streamer, withCoupon: boolean) => void; onClose: () => void }) {
  const [f, setF] = useState<Form>(editing ? formOf(editing) : EMPTY);
  const authNoteId = useId();
  const consoles = useApi<OwnerConsole[]>('/admin/consoles');
  const { run, msg, busy } = useAction();
  const set = (changes: Partial<Form>) => setF((current) => ({ ...current, ...changes }));
  const targetUserId = resolveStreamerTargetUserId(editing, f.email, accounts);
  const alreadyOwner = accountHasActiveConsole(targetUserId, consoles.data);
  const saved = editing?.pix_key_type ? editing.destination_masked : null;      // só a máscara vem para a tela
  const [changePix, setChangePix] = useState(false);
  const keepPix = Boolean(saved) && !changePix;
  const pix = f.pix_type ? PIX_TYPES[f.pix_type] : null;
  const pixProblem = !keepPix && f.pix_type && f.pix_key ? pixError(f.pix_type, f.pix_key) : null;
  // Data de início: de hoje (Brasília) em diante; a data já gravada de uma parceria em andamento continua valendo.
  const today = nowLocalInput().slice(0, 10);
  const started = editing?.started_on ?? null;
  const [dateProblem, setDateProblem] = useState('');   // texto recusado no campo: não salva com o valor anterior
  const [sendingForm, setSendingForm] = useState<'save' | 'coupon' | ''>('');   // só o botão clicado gira
  const save = (withCoupon: boolean) => run(async () => {
    need(!dateProblem, 'Data de início: informe hoje ou uma data futura, no formato dd/mm/aaaa.');
    const body = payload(f, editing, keepPix, alreadyOwner);
    setSendingForm(withCoupon ? 'coupon' : 'save');
    try {
      const row = editing ? await patch<Streamer>(`/admin/streamers/${editing.id}`, body) : await post<Streamer>('/admin/streamers', body);
      onSaved(row, withCoupon);
    } finally { setSendingForm(''); }
  });
  return <Modal title={editing ? `Editar ${editing.name}` : 'Cadastrar streamer'} onClose={onClose}>
    <form className="stack streamer-form" onSubmit={(e) => { e.preventDefault(); void save(false); }}>
      {msg}
      <div className="grid3">
        <Field label="Nome" required><input maxLength={60} value={f.name} onChange={(e) => set({ name: e.target.value })} /></Field>
        <div className="field"><div className="field-label"><span>Plataformas<span className="req" aria-hidden> *</span></span></div>
          <MultiSelect label="Plataformas" options={PLATFORMS} value={f.platforms} onChange={(platforms) => set({ platforms })} /></div>
        <Field label="Comissão (%)" required hint="Sobre o preço cheio"><input inputMode="decimal" maxLength={6} value={f.commission} onChange={(e) => { if (/^\d{0,3}([.,]\d{0,2})?$/.test(e.target.value)) set({ commission: e.target.value }); }} /></Field>
      </div>
      <div className="grid3">
        <Field label="Tipo da chave Pix"><select value={f.pix_type} disabled={keepPix} onChange={(e) => set({ pix_type: e.target.value as PixType | '', pix_key: '' })}>
          <option value="">Selecione</option>{Object.entries(PIX_TYPES).map(([v, t]) => <option key={v} value={v}>{t.label}</option>)}</select></Field>
        <div className="streamer-pix-col">
          <Field label="Chave Pix" hint={keepPix ? 'Cadastrada; é mantida ao salvar' : 'Obrigatória para o repasse'} error={pixProblem && f.pix_key.length >= (pix?.placeholder.length ?? 0) ? pixProblem : undefined}>
            <input maxLength={140} autoComplete="off" readOnly={keepPix} inputMode={pix?.mode} placeholder={pix?.placeholder} value={keepPix ? saved ?? '' : f.pix_key}
              onChange={(e) => set({ pix_key: f.pix_type ? maskPix(f.pix_type, e.target.value) : e.target.value })} /></Field>
          {saved && <button type="button" className="btn sm" onClick={() => { setChangePix(keepPix); set({ pix_type: pixTypeFromApi(editing?.pix_key_type), pix_key: '' }); }}>{keepPix ? 'Alterar chave' : 'Manter a atual'}</button>}
        </div>
        <Field label="E-mail" hint="Recebe as boas-vindas"><input type="email" maxLength={254} autoComplete="off" value={f.email} onChange={(e) => set({ email: e.target.value })} /></Field>
      </div>
      <div className="grid3">
        <Field label="Contato"><input maxLength={120} value={f.contact} onChange={(e) => set({ contact: e.target.value })} /></Field>
        <Field label="Link do canal"><input type="url" maxLength={200} placeholder="https://" value={f.channel_url} onChange={(e) => set({ channel_url: e.target.value })} /></Field>
        <DateFilter label="Data de início" min={started && started < today ? undefined : today} isDateDisabled={(d) => d < today && d !== started}
          value={f.started_on} onChange={(started_on) => set({ started_on })} onProblem={setDateProblem} />
      </div>
      <div className="grid2">
        <Field label="Situação"><select value={f.status} onChange={(e) => set({ status: e.target.value })}>
          <option value="active">Ativo</option><option value="paused">Pausado</option>{editing?.status === 'archived' && <option value="archived">Arquivado</option>}</select></Field>
        <Field label="Conta que já é dona de consoles (antifraude)" hint="Só para o antifraude; não define quem recebe nem autoriza cadastrar consoles">
          <select value={f.owner_user_id} onChange={(e) => set({ owner_user_id: e.target.value })}>
            <option value="">Nenhuma</option>
            {accounts?.map((a) => <option key={a.id} value={a.id}>{a.username} — {a.email}</option>)}
          </select>
        </Field>
      </div>
      {hasAccess && <div className="streamer-auth">
        <Switch
          label={alreadyOwner
            ? <span className="streamer-auth-label">Autorizar a cadastrar consoles <span className="pill green">já é proprietário</span></span>
            : 'Autorizar a cadastrar consoles'}
          checked={alreadyOwner ? true : f.owner_authorized}
          disabled={alreadyOwner}
          describedBy={alreadyOwner ? authNoteId : undefined}
          onChange={(owner_authorized) => { if (!alreadyOwner) set({ owner_authorized }); }}
          help={alreadyOwner
            ? 'Este interruptor só concede permissão para contas que ainda não são proprietárias de console.'
            : 'Autoriza o cadastro de console. O perfil de proprietário só vale depois que a pessoa aceitar os termos de proprietário.'}
        />
        {alreadyOwner && <p id={authNoteId} className="small muted streamer-auth-note">Esta conta já tem console cadastrado (já é proprietário).</p>}
      </div>}
      {(editing?.access === 'linked' || editing?.access === 'invited') && f.email.trim().toLowerCase() !== (editing.email ?? '') &&
        <Alert inline kind="warn">Trocar o e-mail desfaz o vínculo e o convite: a pessoa precisará de um novo código.</Alert>}
      <Field label="Observações"><textarea rows={3} maxLength={500} value={f.notes} onChange={(e) => set({ notes: e.target.value })} /></Field>
      <div className="row">
        <BusyButton key="save" type="submit" className="btn primary" busy={sendingForm === 'save'} busyLabel="Salvando…" disabled={busy}>Salvar</BusyButton>
        {f.status !== 'archived' && <BusyButton key="coupon" className="btn" busy={sendingForm === 'coupon'} busyLabel="Salvando…" disabled={busy} onClick={() => save(true)}>Cadastrar novo cupom do streamer</BusyButton>}
      </div>
    </form>
  </Modal>;
}

function CouponModal({ streamer, onDone, onClose }: { streamer: { id: string; name: string }; onDone: () => void; onClose: () => void }) {
  const coupon = useNewCoupon(onDone, streamer.id);
  return <Modal compact title={`Novo cupom de ${streamer.name}`} onClose={onClose}><div className="stack">{coupon.form(onClose)}</div></Modal>;
}

const pixChangedLabel = (iso: string | null | undefined) => {
  if (!iso) return 'data de alteração desconhecida';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return 'data de alteração desconhecida';
  const ddmm = new Intl.DateTimeFormat('pt-BR', { timeZone: 'America/Fortaleza', day: '2-digit', month: '2-digit' }).format(date);
  return `chave alterada em ${ddmm}`;
};

export function PayoutModal({ streamer, onPaid, onDestinationChanged, onClose }: {
  streamer: Detail;
  onPaid: () => void;
  onDestinationChanged: () => Promise<boolean>;
  onClose: () => void;
}) {
  const { run, msg, busy } = useAction();
  // A mesma chave em um novo clique: o servidor não registra o pagamento duas vezes.
  const [key, setKey] = useState(newKey);
  const [destinationState, setDestinationState] = useState<'idle' | 'reloading' | 'updated' | 'reload_failed'>('idle');
  const today = nowLocalInput().slice(0, 10);      // data de Fortaleza, a mesma que o servidor aceita
  const [paidOn, setPaidOn] = useState(today);
  const [dateProblem, setDateProblem] = useState('');   // texto recusado no campo: paidOn ainda é o valor anterior
  const [proof, setProof] = useState('');
  const [notes, setNotes] = useState('');
  // Só de teste: o valor a registrar é o de teste; o real (se houver) nunca aparece como "não envie Pix".
  const amount = streamer.test_payout ? streamer.test_available_cents ?? 0 : streamer.available_cents;
  const reloadDestination = async () => {
    setDestinationState('reloading');
    const ok = await onDestinationChanged();
    setDestinationState(ok ? 'updated' : 'reload_failed');
  };
  const pay = () => run(async () => {
    need(!dateProblem && paidOn && paidOn <= today, 'Informe a data do Pix, que não pode ser futura.');
    need(!proof.trim() || proof.trim().toLowerCase().startsWith('https://'), 'Informe o link do comprovante com https://.');
    try {
      await post(`/admin/streamers/${streamer.id}/payouts`, { expected_amount_cents: amount, expected_pix_updated_at: streamer.pix_updated_at, paid_on: paidOn, proof_url: proof.trim() || null, notes: notes.trim(), idempotency_key: key });
    } catch (err) {
      if (err instanceof ApiError && err.code === 'destination_changed') {
        setKey(newKey());
        await reloadDestination();
        return;
      }
      throw err;
    }
    setDestinationState('idle');
    onPaid();
  });
  const canPay = Boolean(streamer.pix_key) && !streamer.payout_blocked && destinationState !== 'reloading';
  return <Modal compact title={`Repasse Pix para ${streamer.name}`} onClose={onClose}><div className="stack">
    {msg}
    {destinationState !== 'idle' && (
      <Alert inline kind="warn">
        <div className="stack">
          <span>
            {destinationState === 'reloading'
              ? 'A chave Pix mudou. Recarregando a chave atual… Se você já fez o Pix para a chave anterior, anote isso nas observações antes de registrar.'
              : destinationState === 'updated'
                ? 'A chave Pix mudou. Confira a chave abaixo. Se você já fez o Pix para a chave anterior, anote isso nas observações antes de registrar.'
                : 'A chave Pix mudou, mas não foi possível recarregar o destino agora. Tente recarregar novamente antes de registrar. Se você já fez o Pix para a chave anterior, anote isso nas observações.'}
          </span>
          <div>
            <button type="button" className="btn sm" disabled={destinationState === 'reloading' || busy} onClick={() => { void reloadDestination(); }}>
              Recarregar chave atual
            </button>
          </div>
        </div>
      </Alert>
    )}
    {!streamer.pix_key && (
      <Alert inline kind="warn">A chave Pix foi removida. Não é possível registrar o repasse.</Alert>
    )}
    {streamer.pix_key && streamer.payout_blocked && (
      <Alert inline kind="warn">O repasse por Pix está bloqueado para este streamer.</Alert>
    )}
    {streamer.test_payout
      ? <Alert inline kind="warn"><b>Repasse de TESTE: não envie Pix.</b> Registre {money(amount)} para ensaiar o fluxo; nenhum dinheiro é movido.</Alert>
      : <p>Faça o Pix de <strong>{money(amount)}</strong> no banco e depois registre aqui.</p>}
    <p className="small">
      Chave Pix: <b>{streamer.pix_key ?? 'não cadastrada'}</b>
      {streamer.pix_key && (
        <> · <span title={streamer.pix_updated_at ? dateTime(streamer.pix_updated_at) : undefined}>{pixChangedLabel(streamer.pix_updated_at)}</span></>
      )}
    </p>
    <DateFilter label="Data do Pix" max={today} value={paidOn} onChange={setPaidOn} onProblem={setDateProblem} />
    <Field label="Link do comprovante (opcional)"><input type="url" maxLength={500} value={proof} onChange={(e) => setProof(e.target.value)} /></Field>
    <Field label="Observações (opcional)"><textarea rows={2} maxLength={500} value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
    <BusyButton className="btn primary" busy={busy} busyLabel="Registrando…" disabled={busy || !canPay} onClick={pay}>Marcar como pago</BusyButton>
  </div></Modal>;
}

/** Os mesmos campos do cadastro, um por linha; o que veio da candidatura aparece junto. */
function profileLines(s: Detail, accounts: Account[] | null, alreadyOwner: boolean): [string, React.ReactNode][] {
  const owner = accounts?.find((a) => a.id === s.owner_user_id);
  const form = s.application;
  return [
    ['Nome', s.name],
    ['E-mail', s.email ?? 'Não cadastrado'],
    ['Contato', s.contact ? (/^\d{10,11}$/.test(s.contact) ? maskWhatsapp(s.contact) : s.contact) : 'Não informado'],
    ['Link do canal', s.channel_url ? <a key="c" className="link-purple" href={s.channel_url} target="_blank" rel="noopener noreferrer">{s.channel_url}</a> : 'Não informado'],
    ['Plataformas', platformNames(s.platforms)],
    ['Comissão', percent(s.commission_bps)],
    ['Chave Pix', s.pix_key ? <>{s.pix_key} · <span title={s.pix_updated_at ? dateTime(s.pix_updated_at) : undefined}>{pixChangedLabel(s.pix_updated_at)}</span></> : 'não cadastrada'],
    ['Data de início', s.started_on ? day(s.started_on) : 'Não informada'],
    ['Situação', STATUS[s.status][0]],
    ['Conta que já é dona de consoles (antifraude)', owner ? `${owner.username} — ${owner.email}` : s.owner_user_id ? 'Vinculada' : 'Nenhuma'],
    ['Autorizado a cadastrar consoles', alreadyOwner ? 'Já é proprietário' : s.owner_authorized ? 'Sim' : 'Não'],
    ['Observações', s.notes || 'Sem observações'],
    ...(form ? [
      ['Audiência (declarada)', labelOf(AUDIENCES, form.audience)],
      ['Mensagem da candidatura', form.message || 'Sem mensagem'],
      ['Candidatura', `Enviada em ${dateTime(form.created_at)}${form.email_confirmed_at ? `, e-mail confirmado em ${dateTime(form.email_confirmed_at)}` : ''}. Concordou com os termos versão ${form.terms_version} em ${dateTime(form.terms_accepted_at)}.`],
    ] as [string, React.ReactNode][] : []),
  ];
}

function Values({ label, items }: { label: string; items: [string, number, string][] }) {
  return <dl className={styles.values} aria-label={label}>{items.map(([name, cents, tone]) => <div key={name} className={styles[tone]}>
    <dt>{name}</dt><dd>{money(cents)}</dd>
  </div>)}</dl>;
}

export function DetailModal({ id, version, accounts, onChanged, onCoupon, onEdit, onClose }: { id: string; version: number; accounts: Account[] | null; onChanged: () => void; onCoupon: (s: Detail) => void; onEdit: (s: Detail) => void; onClose: () => void }) {
  // `version` muda quando algo foi criado por cima desta janela: busca de novo.
  const detail = useApi<Detail>(`/admin/streamers/${id}?v=${version}`);
  const consoles = useApi<OwnerConsole[]>('/admin/consoles');
  const [paying, setPaying] = useState(false);
  const [checkingConsole, setCheckingConsole] = useState(false);
  const s = detail.data;
  const detailAlreadyOwner = accountHasActiveConsole(s?.user_id, consoles.data);
  return <Modal title={s ? s.name : 'Streamer'} onClose={onClose}><div className="stack streamer-detail">
    {detail.error && <Alert inline kind="error">{detail.error.message}</Alert>}
    {!s && !detail.error && <div className="skeleton" role="status" aria-label="Carregando" style={{ height: 160 }} />}
    {s && <>
      <Values label="Valores" items={[
        ['Liberado', s.available_cents, 'green'], ['Aguardando o prazo', s.pending_cents, 'cyan'], ['Retido', s.held_cents, 'amber'],
        ...(s.blocked_cents > 0 ? [['Bloqueado', s.blocked_cents, 'red'] as [string, number, string]] : []),
        ['Pago', s.paid_cents, 'purple'],
      ]} />
      {!!(s.test_available_cents || s.test_pending_cents || s.test_held_cents || s.test_paid_cents) && <>
        <p className="small"><span className="pill amber">TESTE</span> sem dinheiro real, fora dos valores acima</p>
        <Values label="Valores de teste" items={[
          ['Liberado', s.test_available_cents ?? 0, 'green'], ['Aguardando o prazo', s.test_pending_cents ?? 0, 'cyan'],
          ['Retido', s.test_held_cents ?? 0, 'amber'], ['Registrado', s.test_paid_cents ?? 0, 'purple'],
        ]} />
      </>}
      {s.test_mixed && <Alert inline kind="warn">Há comissão real e de teste liberadas juntas, e o registro é recusado. Para pagar a real, tire o ID do streamer de TEST_PAYOUT_IDS no servidor.</Alert>}
      {s.access && <p className="small">Acesso: <b>{accessLabel(s)[0]}</b>{s.invite_expires_at ? ` · código vale até ${dateTime(s.invite_expires_at)}` : ''}{detailAlreadyOwner ? ' · já é proprietário' : s.owner_authorized ? ' · autorizado a cadastrar consoles' : ''}</p>}
      {awaitingSetup(s) && <Alert inline kind="warn">Aguardando definição de comissão e cupom. O convite só pode ser enviado depois: edite o cadastro (comissão maior que zero), cadastre o cupom e então envie o e-mail ou gere o código.</Alert>}
      {s.owner_interest_at && <Alert inline kind="info">Tem interesse em alugar o console (registrado em {dateTime(s.owner_interest_at)}). A pessoa pode concluir a adesão sozinha pelo portal.</Alert>}
      {s.payout_blocked && <Alert inline kind="warn">Vínculo desfeito: o repasse por Pix está bloqueado até um novo vínculo ou até a chave ser cadastrada de novo.</Alert>}
      <p className="small">{s.email_sent_at ? `Boas-vindas enviadas em ${dateTime(s.email_sent_at)}${s.email_sent_by_username ? ` por ${s.email_sent_by_username}` : ''}` : 'Boas-vindas ainda não enviadas'}</p>
      <div className={styles.header}><h3>Dados do cadastro</h3>
        <button type="button" className="btn sm" onClick={() => onEdit(s)}>Editar cadastro</button></div>
      <dl className={styles.data}>{profileLines(s, accounts, detailAlreadyOwner).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
      <div className="row">
        <button type="button" className="btn primary" disabled={!(s.available_cents || s.test_available_cents) || s.test_mixed || !s.pix_key || s.payout_blocked} onClick={() => setPaying(true)}>Registrar repasse Pix</button>
        {s.status !== 'archived' && <button type="button" className="btn" onClick={() => onCoupon(s)}>Cadastrar novo cupom do streamer</button>}
        <button type="button" className="btn" onClick={() => setCheckingConsole(true)}>Testar em console</button>
      </div>
      {Boolean(s.owner_match_labels?.length) && <Alert inline kind="warn">
        Coincidência com proprietário de console ({s.owner_match_labels!.join(', ')}). O cupom deste streamer é recusado nos consoles desse proprietário.
      </Alert>}

      <h3>Artes de divulgação</h3>
      {s.has_active_coupon
        ? <div className="row">{ARTS.map(([kind, label]) => <a key={kind} className="btn sm" href={`/api/admin/streamers/${s.id}/arts/${kind}`} download>{label}</a>)}</div>
        : <p className="small muted">As artes saem com o cupom preenchido: cadastre um cupom válido para este streamer (ativo).</p>}

      <h3>Cupons</h3>
      <DataTable limit={5} rows={s.coupons} empty="Nenhum cupom ainda." cols={[
        ['Código', (c) => <strong>{c.code}</strong>],
        ['Situação', (c) => ({ active: 'Ativado', disabled: 'Desativado', expired: 'Vencido', exhausted: 'Esgotado', scheduled: 'Agendado' }[c.state] ?? c.state)],
        ['Usos', (c) => `${c.used} / ${c.max_redemptions ?? '∞'}`],
      ]} />

      <h3>Histórico de cupons utilizados</h3>
      <DataTable limit={3} rows={s.redemptions} empty="Nenhum uso ainda." cols={[
        ['Data', (r) => dateTime(r.created_at)],
        ['Reserva', (r) => <>{r.reservation_code}<div className="small muted">{r.game}</div></>],
        ['Cupom', (r) => r.coupon_code],
        ['Preço cheio', (r) => money(r.price_cents)],
        ['Cliente pagou', (r) => money(r.total_cents)],
        ['Comissão', (r) => r.commission_status
          ? <>{money(r.commission_cents)}<div className="small muted">{COMMISSION_STATUS[r.commission_status] ?? r.commission_status}{r.hold_reason ? `: ${r.hold_reason}` : ''}</div></>
          : <span className="small muted">{r.redemption_status === 'released' ? 'Cupom devolvido' : 'Aguardando a sessão'}</span>],
      ]} />

      <h3>Repasses feitos</h3>
      <DataTable limit={3} rows={s.payouts} empty="Nenhum repasse ainda." cols={[
        ['Pago em', (p) => day(p.paid_on)],
        ['Valor', (p) => <>{money(p.amount_cents)}{p.is_test && <> <span className="pill amber">TESTE</span></>}</>],
        ['Chave', (p) => p.destination_masked],
        ['Registrado por', (p) => p.paid_by_username],
        ['Comprovante', (p) => p.is_test ? 'sem comprovante (teste)' : p.proof_url ? <a className="link-purple" href={p.proof_url} target="_blank" rel="noopener noreferrer">abrir</a> : (p.notes || '—')],
      ]} />
      {paying && (
        <PayoutModal
          streamer={s}
          onClose={() => setPaying(false)}
          onDestinationChanged={async () => {
            const result = await detail.refresh();
            if (result?.ok) {
              onChanged();
              return true;
            }
            return false;
          }}
          onPaid={() => { setPaying(false); detail.reload(); onChanged(); }}
        />
      )}
      {checkingConsole && <ConsoleCheckModal
        title={`Testar ${s.name} em console`}
        path={`/admin/streamers/${s.id}/console-check`}
        hint="Verifica se o cupom do streamer é bloqueado neste console e o motivo (sem expor e-mail ou chave Pix)"
        onClose={() => setCheckingConsole(false)}
      />}
    </>}
  </div></Modal>;
}

/** Financeiro > Streamers: parcerias, cupom de cada um, comissão e repasse manual por Pix. */
/** Card 597 S1b: o que expirou por cadastro incompleto ficou com a plataforma; só o superadministrador devolve. */
function ExpiredCommissions({ onChanged }: { onChanged: () => void }) {
  const expired = useApi<Expired>('/admin/streamers/commissions/expired');
  const [ask, askDialog] = useAsk();
  const page = useAction();
  if (!expired.data?.items?.length) return null;
  const restore = async (item: Expired['items'][number]) => {
    const reason = await ask({ title: `Devolver comissão de ${money(item.amount_cents)}?`, label: 'Motivo', confirm: 'Devolver',
      message: `${item.streamer_name} · reserva ${item.reservation_code}. O valor volta a ficar retido e continua devido; não há prazo de perda.` });
    if (reason) await page.run(async () => {
      await post(`/admin/streamers/commissions/${item.id}/restore`, { reason });
      void expired.reload(); onChanged();
    }, 'Comissão devolvida.');
  };
  return <section className="card stack" aria-label="Valores expirados"><h2>Valores expirados (ficaram com a plataforma)</h2>
    {page.msg}{askDialog}
    <p className="small muted">Reais: {money(expired.data.total_cents)}. Teste: {money(expired.data.test_total_cents)}.</p>
    <DataTable limit={5} rows={expired.data.items} cols={[
      ['Streamer', (h) => h.streamer_name],
      ['Reserva', (h) => h.reservation_code],
      ['Valor', (h) => <>{money(h.amount_cents)}{h.is_test && <div className="small muted">teste</div>}</>],
      ['Expirou em', (h) => dateTime(h.expired_at)],
      ['', (h) => expired.data!.can_restore ? <button type="button" className="btn sm" onClick={() => { void restore(h); }}>Devolver</button> : null],
    ]} />
  </section>;
}

export default function Streamers() {
  const aba = useSearchParams()?.get('aba');
  const [tab, setTab] = useState<'partners' | 'applications'>(aba === 'candidaturas' ? 'applications' : 'partners');
  const applications = useApi<Application[]>('/admin/streamers/applications');
  // Card 685: o aviso em janela pode ser clicado com esta tela já aberta; troca de aba e busca a candidatura nova.
  const reloadApplications = applications.reload;
  const firstAba = useRef(aba);
  useEffect(() => {
    if (firstAba.current === aba) return;
    firstAba.current = aba;
    if (aba === 'candidaturas') { setTab('applications'); void reloadApplications(); }
  }, [aba, reloadApplications]);
  const [only, setOnly] = useState('');
  const [status, setStatus] = useState('');
  const all = useApi<Listing>('/admin/streamers');
  const query = new URLSearchParams({ ...(only && { streamer_id: only }), ...(status && { status }) }).toString();
  const list = useApi<Listing>(`/admin/streamers${query ? `?${query}` : ''}`);
  const held = useApi<Held[]>('/admin/streamers/commissions/review');
  const accounts = useApi<Account[]>('/admin/streamers/owner-accounts');
  const page = useAction();
  const [ask, askDialog] = useAsk();
  const [confirm, confirmDialog] = useConfirm();
  const [form, setForm] = useState<{ editing: Streamer | null } | null>(null);
  const [seeing, setSeeing] = useState<string | null>(null);
  const [couponFor, setCouponFor] = useState<{ id: string; name: string } | null>(null);
  const [matchNotice, setMatchNotice] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  // Fica na tela (e não no menu) para a linha continuar ocupada mesmo se o filtro redesenhar a grade.
  const [working, setWorking] = useState<Record<string, string>>({});   // linha ocupada -> rótulo da ação dela
  const inFlight = useRef(new Set<string>());
  const [deciding, setDeciding] = useState<string[]>([]);   // comissões sendo enviadas (pode haver mais de uma)
  const reload = () => { void all.reload(); void list.reload(); void held.reload(); };
  const done = (message: string) => { reload(); void page.run(async () => {}, message); };

  const sendEmail = async (s: Streamer) => {
    const ok = await confirm({ title: `Enviar e-mail para ${s.name}?`, confirm: 'Enviar', compact: true,
      message: `As boas-vindas, o cupom, a comissão, as regras de recebimento e as artes vão para ${s.email}.${s.access && s.access !== 'linked' ? ' Um código de convite novo vai junto e o anterior deixa de valer.' : ''}${s.email_sent_at ? ` Já houve um envio em ${dateTime(s.email_sent_at)}.` : ''}` });
    if (ok) await rowAction(s.id, 'Enviando e-mail…', async () => { await post(`/admin/streamers/${s.id}/email`, {}); reload(); }, 'E-mail enviado.');
  };
  const rowAction = async (id: string, label: string, request: () => Promise<void>, done?: string) => {
    if (inFlight.current.has(id)) return;
    inFlight.current.add(id); setWorking((rows) => ({ ...rows, [id]: label }));
    try { await page.run(request, done); }
    finally { inFlight.current.delete(id); setWorking(({ [id]: _, ...rows }) => rows); }
  };
  const newCode = async (s: Streamer) => {
    const ok = await confirm({ title: `Gerar novo código para ${s.name}?`, confirm: 'Gerar e enviar', compact: true,
      message: `Um código novo vai para ${s.email}. O código anterior deixa de valer.` });
    if (ok) await rowAction(s.id, 'Enviando código…', async () => { await post(`/admin/streamers/${s.id}/invite`, {}); reload(); }, 'Código enviado por e-mail.');
  };
  const unlink = async (s: Streamer) => {
    const reason = await ask({ title: `Desvincular ${s.name}?`, label: 'Motivo do desvínculo', danger: true, confirm: 'Desvincular',
      message: `A conta @${s.linked_username} deixa de receber por este cadastro. O Stripe fica retido até um novo vínculo; o Pix fica bloqueado até um novo vínculo ou até a chave ser cadastrada de novo. Quem for vinculado depois recebe as comissões ainda não enviadas.` });
    if (reason) await rowAction(s.id, 'Desvinculando…', async () => { await post(`/admin/streamers/${s.id}/unlink`, { reason }); reload(); }, 'Conta desvinculada.');
  };
  const remove = async (s: Streamer) => {
    // Card 614: avisa o que poderá ser reaberto; nada é reaberto sozinho.
    const held = (applications.data ?? []).filter((a) => a.status === 'duplicate' && !a.reopen_expired && a.conflict?.kind === 'streamer' && a.conflict.id === s.id).length;
    const notice = held === 1 ? '1 candidatura duplicada conflita com este streamer. Depois de excluir, ela poderá ser reavaliada'
      : `${held} candidaturas duplicadas conflitam com este streamer. Depois de excluir, elas poderão ser reavaliadas`;
    const reason = await ask({ title: `Excluir ${s.name}?`, label: 'Motivo da exclusão', danger: true, confirm: 'Excluir',
      message: <>Sem movimento, o cadastro e os cupons são apagados. Com histórico, o cadastro é arquivado e os cupons desativados.
        {held > 0 && <Alert inline kind="info">{notice} em Candidaturas → Duplicadas. Nada é reaberto sozinho.</Alert>}</> });
    if (reason) await rowAction(s.id, 'Excluindo…', async () => {
      const r = await del<{ archived: boolean }>(`/admin/streamers/${s.id}`, { reason });
      setMatchNotice(null);
      if (only === s.id && !r.archived) setOnly('');
      reload(); void applications.reload();
    }, 'Feito.');
  };
  const decide = async (item: Held, action: 'release' | 'reject') => {
    const reason = await ask({ title: `${action === 'release' ? 'Liberar' : 'Rejeitar'} comissão de ${money(item.amount_cents)}?`, label: 'Motivo',
      message: `${item.streamer_name} · reserva ${item.reservation_code}. ${item.hold_reason ?? ''}`, danger: action === 'reject', confirm: action === 'release' ? 'Liberar' : 'Rejeitar' });
    if (!reason) return;
    setDeciding((ids) => [...ids, item.id]);
    try {
      await page.run(async () => {
        await post(`/admin/streamers/commissions/${item.id}/${action}`, { reason, expected_version: item.version, idempotency_key: newKey() });
        reload();
      }, action === 'release' ? 'Comissão liberada.' : 'Comissão rejeitada.');
    } finally { setDeciding((ids) => ids.filter((id) => id !== item.id)); }
  };

  // API antiga não devolve `access`: a tela esconde o que ela não atende.
  const hasAccess = !list.data?.items.some((s) => s.access === undefined);
  const t = list.data?.totals;
  return <div className="stack">
    <AdminHeader eyebrow="Financeiro" title="Streamers" subtitle="Parcerias, cupom de cada canal, comissão e repasse por Pix." />
    {page.msg}{matchNotice && <Alert inline kind="warn">{matchNotice}</Alert>}{askDialog}{confirmDialog}
    <div className="tabs" role="group" aria-label="Parcerias">
      <button type="button" className={tab === 'partners' ? 'on' : ''} aria-pressed={tab === 'partners'} onClick={() => setTab('partners')}>Parceiros</button>
      <button type="button" className={tab === 'applications' ? 'on' : ''} aria-pressed={tab === 'applications'} onClick={() => setTab('applications')}>
        Candidaturas{applications.data?.some((a) => a.status === 'new') ? ` (${applications.data.filter((a) => a.status === 'new').length})` : ''}</button>
    </div>
    {tab === 'applications' ? <StreamerApplications rows={applications.data} error={applications.error} reload={() => void applications.reload()} onStreamer={setSeeing}
      onChanged={(message) => { void applications.reload(); done(message); }} /> : <>
    <StreamerSales />
    <section className="card stack" aria-label="Parceiros"><h2>Parceiros</h2>
      <div><button type="button" className="btn primary" onClick={() => { setMatchNotice(null); setForm({ editing: null }); }}>Cadastrar novo</button></div>
      <div className="grid3">
        <Field label="Streamer"><select value={only} onChange={(e) => { setMatchNotice(null); setOnly(e.target.value); }}>
          <option value="">Todos</option>{all.data?.items.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select></Field>
        <Field label="Situação"><select value={status} onChange={(e) => { setMatchNotice(null); setStatus(e.target.value); }}>
          <option value="">Ativos e pausados</option><option value="active">Ativos</option><option value="paused">Pausados</option><option value="archived">Arquivados</option></select></Field>
      </div>
      {t && <div className="row" data-testid="totais">
        <span>A receber <strong>{money(t.receivable_cents)}</strong></span>
        <span>Liberado <strong>{money(t.available_cents)}</strong></span>
        <span>Retido <strong>{money(t.held_cents)}</strong></span>
        <span>Pago <strong>{money(t.paid_cents)}</strong></span>
        <span>Cupons usados <strong>{t.coupons_used}</strong></span>
      </div>}
      <div className="streamers-grid"><DataTable limit={10} rows={list.data?.items ?? null} error={list.error?.message} empty="Nenhum streamer encontrado." cols={[
        ['Nome', (s) => <strong>{s.name}</strong>],
        ['Cupom', (s) => s.coupon_code ?? '—'],
        ['Status', (s) => <span className={`pill ${STATUS[s.status][1]}`}>{STATUS[s.status][0]}</span>],
        ['Cupom ativo', (s) => <span className={`pill ${s.has_active_coupon ? 'green' : ''}`}>{s.has_active_coupon ? 'Sim' : 'Não'}</span>],
        ['Status do\u00a0cupom', (s) => <span className={`pill ${couponStatus(s)[1]}`}>{couponStatus(s)[0]}</span>],
        ['Usados /\u00a0disponíveis', (s) => couponsUsage(s)],
        ['A receber', (s) => money(s.receivable_cents)],
        ['E-mail', (s) => <span className={`pill ${s.email_sent ? 'green' : ''}`} title={s.email_sent_at ? `Enviado em ${dateTime(s.email_sent_at)}` : undefined}>{s.email_sent ? 'Sim' : 'Não'}</span>],
        ...(hasAccess ? [['Acesso', (s: Streamer) => <span className={`pill ${accessLabel(s)[1]}`} style={{ whiteSpace: 'normal' }}>{accessLabel(s)[0]}</span>] as [string, (s: Streamer) => React.ReactNode]] : []),
        ['', (s) => <DropdownActions label={`Ações de ${s.name}`} loading={s.id in working} loadingLabel={working[s.id] ?? 'Salvando…'} actions={[
          { id: 'view', label: 'Ver', execute: () => { setMatchNotice(null); setSeeing(s.id); } },
          { id: 'edit', label: 'Editar', execute: () => { setMatchNotice(null); setForm({ editing: s }); } },
          { id: 'email', label: 'E-mail', disabled: !s.email || !s.has_active_coupon || awaitingSetup(s), execute: () => { void sendEmail(s); } },
          ...(!s.access ? [] : s.access === 'linked' ? [{ id: 'unlink', label: 'Desvincular', execute: () => { void unlink(s); } }]
            : s.status === 'archived' ? [] : [{ id: 'invite', label: 'Gerar novo código', disabled: !s.email || awaitingSetup(s), execute: () => { void newCode(s); } }]),
          ...(s.status === 'archived' ? [] : [{ id: 'pause', label: s.status === 'paused' ? 'Reativar' : 'Pausar',
            execute: () => { void rowAction(s.id, 'Salvando…', async () => { await patch(`/admin/streamers/${s.id}`, { status: s.status === 'paused' ? 'active' : 'paused' }); reload(); }); } }]),
          { id: 'delete', label: 'Excluir', execute: () => { void remove(s); } },
        ]} />],
      ]} /></div>
      <p className="small muted">A ação “E-mail” exige e-mail cadastrado e cupom válido.</p>
    </section>

    {Boolean(held.data?.length) && <section className="card stack" aria-label="Comissões retidas"><h2>Comissões retidas para análise</h2>
      <DataTable limit={5} rows={held.data} cols={[
        ['Streamer', (h) => h.streamer_name],
        ['Reserva', (h) => <>{h.reservation_code}<div className="small muted">{h.game}</div></>],
        ['Valor', (h) => money(h.amount_cents)],
        ['Motivo', (h) => h.hold_reason ?? '—'],
        ['', (h) => <DropdownActions label={`Decidir comissão ${h.reservation_code}`} loading={deciding.includes(h.id)} loadingLabel="Salvando…" actions={[
          { id: 'release', label: 'Liberar', execute: () => { void decide(h, 'release'); } },
          { id: 'reject', label: 'Rejeitar', execute: () => { void decide(h, 'reject'); } },
        ]} />],
      ]} />
    </section>}

    <ExpiredCommissions onChanged={reload} />
    </>}

    {seeing && <DetailModal id={seeing} version={version} accounts={accounts.data} onEdit={(s) => { setMatchNotice(null); setForm({ editing: s }); }} onClose={() => setSeeing(null)} onChanged={reload} onCoupon={(s) => setCouponFor({ id: s.id, name: s.name })} />}
    {form && <StreamerForm hasAccess={hasAccess} editing={form.editing} accounts={accounts.data} onClose={() => setForm(null)} onSaved={(row, withCoupon) => {
      setForm(null); setVersion((v) => v + 1);
      setMatchNotice(row.owner_match_labels?.length
        ? `Atenção: o cadastro de ${row.name} coincide com um proprietário de console (${row.owner_match_labels.join(', ')}). O cupom será recusado nos consoles desse proprietário.`
        : null);
      done('Cadastro salvo.'); if (withCoupon) setCouponFor({ id: row.id, name: row.name });
    }} />}
    {couponFor && <CouponModal streamer={couponFor} onClose={() => setCouponFor(null)} onDone={() => { setVersion((v) => v + 1); done('Cupom criado.'); }} />}
  </div>;
}
