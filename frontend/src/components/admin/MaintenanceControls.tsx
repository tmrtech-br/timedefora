'use client';

import { useState, type FormEvent } from 'react';
import { api, ApiError } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useApi } from '@/lib/hooks';
import { Alert, Field, Modal } from '../ui';
import { maintenanceDate, type MaintenanceState } from '../MaintenanceGate';
import DateTimeField, { isLocalDateTime } from './DateTimeField';
import { fromLocalInput, nowLocalInput, toLocalInput, useConfirm } from './common';
import styles from './MaintenanceControls.module.css';
import { BusyButton } from '@/components/busy/Busy';

const messageDefault = 'Estamos realizando uma manutenção. Tente acessar novamente mais tarde.';
const stateLabels = { off: 'Desligada', scheduled: 'Programada', active: 'Ativa' };
const stateTone = { off: '', scheduled: 'amber', active: 'red' } as const;
const END_BEFORE_START_MSG = 'A data e hora final não podem ser anteriores à data e hora inicial.';
type Mode = 'immediate' | 'scheduled' | 'extend';
type Conflict = { code: string; player: string; console: string; starts_at: string; blocked_until: string };

export default function MaintenanceControls() {
  const { me } = useAuth();
  return me?.roles.includes('superadmin') ? <Controls /> : null;
}

function Controls() {
  const { data, reload } = useApi<MaintenanceState>('/maintenance', 5000);
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<Mode>('immediate');
  const [starts, setStarts] = useState('');
  const [ends, setEnds] = useState('');
  const [startsErr, setStartsErr] = useState('');
  const [endsErr, setEndsErr] = useState('');
  const [message, setMessage] = useState(messageDefault);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirm, dialog] = useConfirm();
  const state = data?.state;
  const conflicts = error?.data.conflicts as Conflict[] | undefined;

  function show(next: Mode) {
    setMode(next);
    setStarts('');
    setEnds(next === 'extend' ? toLocalInput(data?.ends_at) : '');
    setStartsErr('');
    setEndsErr('');
    setMessage(next === 'extend' ? data?.message ?? messageDefault : messageDefault);
    setError(null);
    setOpen(true);
  }

  async function mutate(method: string, json?: unknown) {
    setBusy(true);
    setError(null);
    try {
      await api('/admin/maintenance', { method, json });
      setOpen(false);
      reload();
    } catch (err) {
      setError(err instanceof ApiError ? err : new ApiError(0, { detail: 'Não foi possível atualizar a manutenção.' }));
    } finally {
      setBusy(false);
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setStartsErr('');
    setEndsErr('');
    setError(null);

    if (mode === 'scheduled' && !isLocalDateTime(starts)) {
      setStartsErr('Informe a data e hora de início.');
      return;
    }
    if (!isLocalDateTime(ends)) {
      setEndsErr('Informe a data e hora de término.');
      return;
    }

    const start = mode === 'scheduled' ? fromLocalInput(starts)! : mode === 'extend' ? data?.starts_at : undefined;
    const end = fromLocalInput(ends)!;
    const startMs = start ? Date.parse(start) : Date.now();
    const endMs = Date.parse(end);

    if (Number.isFinite(startMs) && endMs < startMs) {
      setEndsErr(END_BEFORE_START_MSG);
      return;
    }

    if (!await confirm({
      title: 'Confirmar manutenção',
      confirm: 'Confirmar',
      compact: true,
      message: <>De {start ? maintenanceDate(start) : 'agora'} até {maintenanceDate(end)} (Brasília).</>,
    })) return;

    await mutate(mode === 'extend' ? 'PATCH' : 'PUT', { starts_at: start, ends_at: end, message });
  }

  async function stop() {
    const title = state === 'scheduled' ? 'Cancelar programação' : 'Encerrar manutenção';
    if (await confirm({ title, confirm: title, compact: true, message: 'O sistema voltará à disponibilidade normal.' })) {
      await mutate('DELETE');
    }
  }

  const endMin = mode === 'scheduled'
    ? (isLocalDateTime(starts) ? starts : undefined)
    : mode === 'extend'
      ? toLocalInput(data?.starts_at)
      : nowLocalInput();

  return <section className={`card stack ${styles.card}`}>
    <div className={styles.header}>
      <div className={styles.summary}>
        <h2 className={styles.title}>Sistema em manutenção</h2>
        <p className={styles.statusRow}>
          <span className={`pill ${state ? stateTone[state] : ''}`}>{state ? stateLabels[state] : 'Consultando…'}</span>
          {data?.starts_at && state === 'scheduled' && <span>Início: {maintenanceDate(data.starts_at)}</span>}
          {data?.ends_at && <span>Previsão de término: {maintenanceDate(data.ends_at)}</span>}
        </p>
      </div>
      <div className={styles.actions}>
        {state === 'off' && <button type="button" className="btn sm" onClick={() => show('immediate')}>Sistema em manutenção</button>}
        {state && state !== 'off' && <>
          <button type="button" className="btn sm" disabled={busy} onClick={() => show('extend')}>Alterar término</button>
          <button type="button" className="btn sm danger" disabled={busy} onClick={stop}>{state === 'scheduled' ? 'Cancelar programação' : 'Encerrar manutenção'}</button>
        </>}
      </div>
    </div>
    {!open && error && <Alert inline kind="error">{error.message}</Alert>}
    {open && <Modal title="Sistema em manutenção" compact onClose={() => !busy && setOpen(false)}>
      <form className={styles.form} noValidate onSubmit={save}>
        {mode !== 'extend' && <Field label="Quando iniciar"><select value={mode} onChange={(event) => {
          setMode(event.target.value as Mode);
          setStartsErr('');
          setEndsErr('');
          setError(null);
        }}>
          <option value="immediate">Executar manutenção imediatamente</option>
          <option value="scheduled">Programar manutenção</option>
        </select></Field>}
        {mode === 'extend' && data?.starts_at && (
          <p className={styles.periodNote}>Início atual: <b>{maintenanceDate(data.starts_at)}</b> (Brasília)</p>
        )}
        <div className={styles.periodGrid}>
          {mode === 'scheduled' && (
            <DateTimeField label="Início (Brasília)" required value={starts} error={startsErr}
              onChange={(value) => { setStarts(value); setStartsErr(''); setEndsErr(''); }} />
          )}
          <DateTimeField label="Previsão de término (Brasília)" required value={ends} min={endMin} error={endsErr}
            onChange={(value) => { setEnds(value); setEndsErr(''); }} />
        </div>
        <Field label="Mensagem aos usuários">
          <textarea className={styles.textarea} maxLength={500} value={message} onChange={(event) => setMessage(event.target.value)} />
        </Field>
        {error && <Alert inline kind="error">{error.message}</Alert>}
        {conflicts && <ul className={styles.conflicts}>{conflicts.map((item) => <li key={item.code}>
          {item.code} · {item.player} · {item.console} · {maintenanceDate(item.starts_at)} a {maintenanceDate(item.blocked_until)}
        </li>)}</ul>}
        <div className={styles.modalActions}>
          <button type="button" className="btn" disabled={busy} onClick={() => setOpen(false)}>Cancelar</button>
          <BusyButton type="submit" className="btn primary" busy={busy} busyLabel="Salvando…" disabled={busy}>Revisar período</BusyButton>
        </div>
      </form>
    </Modal>}
    {dialog}
  </section>;
}
