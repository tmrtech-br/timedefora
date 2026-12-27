'use client';
import { BusyButton } from '@/components/busy/Busy';
import { useState } from 'react';
import { Alert, Field, Modal, Switch } from '@/components/ui';
import { get, patch, post } from '@/lib/api';
import { useApi } from '@/lib/hooks';
import { dateTime, moneyWithCents as money } from '@/lib/format';
import { useSeesMoney } from '@/lib/useSeesMoney';
import DateTimeField, { isLocalDateTime } from './DateTimeField';
import { DataTable, DropdownActions, fromLocalInput, NewRecord, nowLocalInput, toLocalInput, useAction, useDelete } from './common';

type Coupon = {
  id: string; code: string; description: string; discount_type: 'percent' | 'fixed'; discount_value: number;
  max_redemptions: number | null; per_user_limit: number; min_minutes: number | null; game_id: string | null;
  valid_from: string | null; valid_until: string | null; active: boolean; used: number; pending: number;
  state: 'active' | 'disabled' | 'expired' | 'exhausted' | 'scheduled';
  streamer_id?: string | null; streamer_name?: string | null;
};
type ConsoleOption = { id: string; code: string; name: string };
type ConsoleCheck = { blocked: boolean; subcode: string | null; reasons: string[]; reason_labels: string[]; detail: string };

/** O estado vem do servidor, pelas mesmas condições com que o checkout recusa o cupom. */
const STATES: Record<Coupon['state'], { label: string; tone: string; hint: string }> = {
  active: { label: 'Ativado', tone: 'green', hint: 'Disponível no checkout.' },
  disabled: { label: 'Desativado', tone: '', hint: 'Desligado no painel: o checkout recusa.' },
  expired: { label: 'Vencido', tone: 'amber', hint: 'A validade terminou: o checkout recusa.' },
  exhausted: { label: 'Esgotado', tone: 'red', hint: 'O limite total de usos foi atingido.' },
  scheduled: { label: 'Agendado', tone: 'cyan', hint: 'A validade ainda não começou.' },
};

/** A tela é publicada antes de a API local reiniciar. A API anterior não manda `state`: deriva do que ela já
 *  informa (reservas ainda não pagas não vêm nela, então não entram na conta). */
function legacyState(c: Coupon): Coupon['state'] {
  if (!c.active) return 'disabled';
  if (c.valid_until && new Date(c.valid_until).getTime() <= Date.now()) return 'expired';
  if (c.max_redemptions != null && c.used >= c.max_redemptions) return 'exhausted';
  if (c.valid_from && new Date(c.valid_from).getTime() > Date.now()) return 'scheduled';
  return 'active';
}

const stateOf = (c: Coupon) => STATES[c.state ?? legacyState(c)];

const discount = (c: Pick<Coupon, 'discount_type' | 'discount_value'>) =>
  c.discount_type === 'percent' ? `${c.discount_value}%` : money(c.discount_value);

type Limits = { description: string; max_redemptions: string; per_user_limit: number; valid_until: string };

/** Só algarismos: sinal, letra e separador não entram (o <input type="number"> aceita "-" e "e"). */
function DigitsInput({ value, onValue, ...rest }: Omit<React.InputHTMLAttributes<HTMLInputElement>, 'value' | 'onChange' | 'type'> & { value: string; onValue: (v: string) => void }) {
  return <input {...rest} inputMode="numeric" maxLength={9} autoComplete="off" value={value} onChange={(e) => { if (/^\d*$/.test(e.target.value)) onValue(e.target.value); }} />;
}

/** A13: o erro aparece no próprio campo. */
type Errors = { code?: string; discount_value?: string; max_redemptions?: string; per_user_limit?: string; valid_until?: string };

function limitErrors(form: Limits, validUntilChanged: boolean): Errors {
  return {
    ...(!(form.max_redemptions === '' || Number(form.max_redemptions) >= 1) && { max_redemptions: 'Limite total deve ser 1 ou mais (ou vazio para sem limite).' }),
    ...(!(Number.isInteger(form.per_user_limit) && form.per_user_limit >= 1) && { per_user_limit: 'Limite por usuário deve ser 1 ou mais.' }),
    ...(validUntilChanged && form.valid_until && !(isLocalDateTime(form.valid_until) && form.valid_until > nowLocalInput()) && { valid_until: '“Válido até” deve ser uma data futura.' }),
  };
}

function LimitFields<T extends Limits>({ form, onChange, perUserLocked, errors = {} }: { form: T; onChange: (form: T) => void; perUserLocked?: boolean; errors?: Errors }) {
  return <>
    <div className="grid3">
      <Field label="Limite total" hint="Vazio = sem limite" error={errors.max_redemptions}><DigitsInput value={form.max_redemptions} onValue={(max_redemptions) => onChange({ ...form, max_redemptions })} /></Field>
      <Field label="Limite por usuário" required error={errors.per_user_limit} hint={perUserLocked ? 'Indisponível até a API ser reiniciada.' : undefined}><DigitsInput disabled={perUserLocked} value={String(form.per_user_limit || '')} onValue={(v) => onChange({ ...form, per_user_limit: Number(v) })} /></Field>
    </div>
    <Field label="Descrição (opcional)" hint="Anotação interna"><input maxLength={200} value={form.description} onChange={(e) => onChange({ ...form, description: e.target.value })} /></Field>
    <div className="pricing-validity"><DateTimeField label="Válido até (opcional)" min={nowLocalInput()} value={form.valid_until} onChange={(valid_until) => onChange({ ...form, valid_until })} />{errors.valid_until && <p className="small" role="alert" style={{ color: 'var(--red)', margin: 0 }}>{errors.valid_until}</p>}</div>
  </>;
}

const EMPTY = { code: '', discount_type: 'percent', discount_value: 10, description: '', max_redemptions: '', per_user_limit: 1, valid_until: '', game_id: '' };

/** Cadastro de cupom usado em Preços e em Financeiro > Streamers (lá o cupom já nasce ligado ao streamer).
 *  O estado fica em quem chama: fechar a janela não apaga o que foi digitado. */
export function useNewCoupon(onCreated: (row: Coupon) => void, streamerId?: string) {
  const creating = useAction();
  const [c, setC] = useState(EMPTY);
  // erros só depois da primeira tentativa; a partir daí acompanham o que se digita
  const [tried, setTried] = useState(false);
  const errors: Errors = {
    ...(!/^[A-Z0-9]{3,30}$/.test(c.code) && { code: 'Código do cupom: 3 a 30 letras (A-Z) ou números, sem espaços.' }),
    ...(!(c.discount_value > 0) ? { discount_value: 'Informe um valor de desconto maior que zero.' } : c.discount_type === 'percent' && c.discount_value > 100 ? { discount_value: 'Desconto percentual deve ser no máximo 100%.' } : {}),
    ...limitErrors(c, true),
  };
  const shown = tried ? errors : {};

  const create = (close: () => void) => creating.run(async () => {
    setTried(true);
    if (Object.keys(errors).length) return;
    const row = await post<Coupon>('/admin/coupons', { ...c, max_redemptions: c.max_redemptions ? Number(c.max_redemptions) : null, valid_until: fromLocalInput(c.valid_until), game_id: c.game_id || null, ...(streamerId && { streamer_id: streamerId }) });
    setC(EMPTY); setTried(false); close(); onCreated(row);
  });

  const form = (close: () => void) => <>{creating.msg}<div className="grid3">
    <Field label="Código" required error={shown.code}><input maxLength={30} value={c.code} onChange={(e) => setC({ ...c, code: e.target.value.toUpperCase() })} /></Field>
    <Field label="Tipo" required><select value={c.discount_type} onChange={(e) => setC({ ...c, discount_type: e.target.value })}><option value="percent">Percentual</option><option value="fixed">Valor fixo (centavos)</option></select></Field>
    <Field label="Valor" required error={shown.discount_value} hint={c.discount_type === 'percent' ? '1 a 100 (%)' : 'em centavos'}><DigitsInput value={String(c.discount_value || '')} onValue={(v) => setC({ ...c, discount_value: Number(v) })} /></Field>
  </div>
  <LimitFields form={c} onChange={setC} errors={shown} />
  <BusyButton className="btn primary" busy={creating.busy} busyLabel="Criando…" disabled={creating.busy} onClick={() => create(close)}>Criar</BusyButton></>;

  return { form, clear: () => { setTried(false); creating.clear(); } };
}

function CouponConsoleCheckModal({ coupon, onClose }: { coupon: Coupon; onClose: () => void }) {
  const consoles = useApi<ConsoleOption[]>('/admin/consoles');
  const [consoleId, setConsoleId] = useState('');
  const [result, setResult] = useState<ConsoleCheck | null>(null);
  const { run, msg, busy } = useAction();
  const check = () => run(async () => {
    if (!consoleId) return;
    setResult(await get<ConsoleCheck>(`/admin/coupons/${coupon.id}/console-check?console_id=${encodeURIComponent(consoleId)}`));
  });
  return <Modal compact title={`Testar cupom ${coupon.code} em console`} onClose={onClose}><div className="stack">
    {msg}
    {consoles.error && <Alert inline kind="error">{consoles.error.message}</Alert>}
    <Field label="Console" hint="Verifica bloqueio de cupom de parceria sem expor e-mail ou chave Pix">
      <select value={consoleId} onChange={(e) => { setConsoleId(e.target.value); setResult(null); }}>
        <option value="">Selecione um console</option>
        {(consoles.data ?? []).map((item) => <option key={item.id} value={item.id}>{item.code} · {item.name}</option>)}
      </select>
    </Field>
    <BusyButton className="btn primary" busy={busy} busyLabel="Testando…" disabled={busy || !consoleId} onClick={check}>Testar</BusyButton>
    {result && <Alert inline kind={result.blocked ? 'warn' : 'ok'}>{result.detail}</Alert>}
  </div></Modal>;
}

export default function Coupons({ games }: { games: { id: string; title: string }[] | null }) {
  const cp = useApi<Coupon[]>('/admin/coupons');
  const deletion = useDelete();
  const seesMoney = useSeesMoney();
  const page = useAction();
  // Erros aparecem dentro da janela aberta, não atrás dela; cada janela tem os seus.
  const editing = useAction();
  const [edit, setEdit] = useState<(Limits & { coupon: Coupon; active: boolean }) | null>(null);
  const [checking, setChecking] = useState<Coupon | null>(null);
  // A API devolve o cupom gravado: a grade é atualizada sem buscar a lista de novo.
  const replace = (row: Coupon) => cp.setData((rows) => rows?.map((item) => (item.id === row.id ? { ...item, ...row } : item)) ?? null);
  const done = (message: string) => page.run(async () => {}, message);
  const newCoupon = useNewCoupon((row) => { cp.setData((rows) => [{ ...row, used: row.used ?? 0 }, ...(rows ?? [])]); done('Cupom criado.'); });

  const save = () => editing.run(async () => {
    if (!edit) return;
    const before = edit.coupon;
    const validUntilChanged = edit.valid_until !== toLocalInput(before.valid_until);
    if (Object.keys(limitErrors(edit, validUntilChanged)).length) return;
    const max = edit.max_redemptions ? Number(edit.max_redemptions) : null;
    // Só o que mudou: um cupom já vencido continua editável sem exigir nova data.
    const changes = {
      ...(edit.description !== (before.description ?? '') && { description: edit.description }),
      ...(max !== before.max_redemptions && { max_redemptions: max }),
      ...(edit.per_user_limit !== before.per_user_limit && { per_user_limit: edit.per_user_limit }),
      ...(validUntilChanged && { valid_until: fromLocalInput(edit.valid_until) }),
      ...(edit.active !== before.active && { active: edit.active }),
    };
    replace(await patch<Coupon>(`/admin/coupons/${before.id}`, changes));
    setEdit(null); done('Cupom atualizado.');
  });

  const openEdit = (coupon: Coupon) => { editing.clear(); setEdit({ coupon, description: coupon.description ?? '', max_redemptions: String(coupon.max_redemptions ?? ''),
    per_user_limit: coupon.per_user_limit, valid_until: toLocalInput(coupon.valid_until), active: coupon.active }); };

  const game = (id: string | null) => (id ? games?.find((g) => g.id === id)?.title ?? 'Um jogo específico' : 'Todos os jogos');

  return (
    <section className="card stack" aria-label="Cupons"><h2>Cupons</h2>
      {page.msg}
      {deletion.dialog}
      <NewRecord title="Novo cupom" onClose={newCoupon.clear}>{newCoupon.form}</NewRecord>
      <DataTable limit={5} rows={cp.data} error={cp.error?.message} cols={[
        ['Código', (r) => <><strong>{r.code}</strong>{r.description && <div className="small muted">{r.description}</div>}</>],
        ['Status', (r) => <span className={`pill ${stateOf(r).tone}`} title={stateOf(r).hint}>{stateOf(r).label}</span>],
        ...(seesMoney ? [['Desconto', (r: Coupon) => discount(r)] as [string, (r: Coupon) => React.ReactNode]] : []),
        ['Usos', (r) => <>{r.used}/{r.max_redemptions ?? '∞'}{r.pending > 0 && <div className="small muted">+{r.pending} aguardando pagamento</div>}</>],
        ['Por usuário', (r) => r.per_user_limit],
        ['Validade', (r) => dateTime(r.valid_until)],
        ['', (r) => <DropdownActions label={`Ações do cupom ${r.code}`} actions={[
          { id: 'toggle', label: r.active ? 'Desativar' : 'Ativar', execute: () => page.run(async () => { replace(await patch<Coupon>(`/admin/coupons/${r.id}`, { active: !r.active })); }) },
          { id: 'check-console', label: 'Testar em console', execute: () => setChecking(r) },
          { id: 'edit', label: 'Editar', execute: () => openEdit(r) },
          { id: 'delete', label: 'Excluir', execute: () => deletion.remove(`/admin/coupons/${r.id}`, `Excluir o cupom ${r.code}?`, (request) => page.run(async () => { await request(); cp.setData((rows) => rows?.filter((item) => item.id !== r.id) ?? null); }, 'Cupom excluído.')) },
        ]} />],
      ]} />
      {checking && <CouponConsoleCheckModal coupon={checking} onClose={() => setChecking(null)} />}
      {edit && <Modal compact title={`Editar cupom ${edit.coupon.code}`} onClose={() => setEdit(null)}><div className="stack">
        {editing.msg}
        <p className="small muted">{seesMoney && <>{discount(edit.coupon)} de desconto · </>}{game(edit.coupon.game_id)}{edit.coupon.min_minutes ? ` · mínimo de ${edit.coupon.min_minutes} min` : ''}. Código, desconto e jogo não mudam: para outro desconto, crie um novo cupom. Reservas já feitas mantêm o preço.</p>
        <Switch label="Cupom ativado" checked={edit.active} onChange={(active) => setEdit({ ...edit, active })} />
        <LimitFields form={edit} onChange={setEdit} perUserLocked={!edit.coupon.state} errors={limitErrors(edit, edit.valid_until !== toLocalInput(edit.coupon.valid_until))} />
        <BusyButton className="btn primary" busy={editing.busy} busyLabel="Salvando…" disabled={editing.busy} onClick={save}>Salvar alterações</BusyButton>
      </div></Modal>}
    </section>
  );
}
