'use client';

import { useState, type FormEvent } from 'react';
import { api, ApiError } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useApi } from '@/lib/hooks';
import { Alert, Field, Modal } from '../ui';
import { maintenanceDate, type MaintenanceState } from '../MaintenanceGate';
import { useConfirm } from './common';

const messageDefault = 'Estamos realizando uma manutenção. Tente acessar novamente mais tarde.';
const stateLabels = { off: 'Desligada', scheduled: 'Programada', active: 'Ativa' };
const toUtc = (value: string) => new Date(value + ':00-03:00').toISOString();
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
  const [message, setMessage] = useState(messageDefault);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirm, dialog] = useConfirm();
  const state = data?.state;
  const conflicts = error?.data.conflicts as Conflict[] | undefined;

  function show(next: Mode) {
    setMode(next);
    setStarts('');
    setEnds('');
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
    const start = mode === 'scheduled' ? toUtc(starts) : mode === 'extend' ? data?.starts_at : undefined;
    const end = toUtc(ends);
    if (!await confirm({ title: 'Confirmar manutenção', confirm: 'Confirmar',
      message: <>De {start ? maintenanceDate(start) : 'agora'} até {maintenanceDate(end)} (Brasília).</> })) return;
    await mutate(mode === 'extend' ? 'PATCH' : 'PUT', { starts_at: start, ends_at: end, message });
  }

  async function stop() {
    const title = state === 'scheduled' ? 'Cancelar programação' : 'Encerrar manutenção';
    if (await confirm({ title, confirm: title, message: 'O sistema voltará à disponibilidade normal.' })) {
      await mutate('DELETE');
    }
  }

  return <section className="card stack">
    <h2>Sistema em manutenção</h2>
    <p>{state ? stateLabels[state] : 'Consultando situação…'}{data?.ends_at && ` · Previsão de término ${maintenanceDate(data.ends_at)}`}</p>
    <div className="row">
      {state === 'off' && <button className="btn" onClick={() => show('immediate')}>Sistema em manutenção</button>}
      {state && state !== 'off' && <>
        <button className="btn" disabled={busy} onClick={() => show('extend')}>Alterar término</button>
        <button className="btn danger" disabled={busy} onClick={stop}>{state === 'scheduled' ? 'Cancelar programação' : 'Encerrar manutenção'}</button>
      </>}
    </div>
    {!open && error && <Alert inline kind="error">{error.message}</Alert>}
    {open && <Modal title="Sistema em manutenção" onClose={() => !busy && setOpen(false)}>
      <form className="stack" onSubmit={save}>
        {mode !== 'extend' && <Field label="Quando iniciar"><select value={mode} onChange={event => setMode(event.target.value as Mode)}>
          <option value="immediate">Executar manutenção imediatamente</option>
          <option value="scheduled">Programar manutenção</option>
        </select></Field>}
        {mode === 'scheduled' && <Field label="Início (Brasília)" required>
          <input type="datetime-local" required value={starts} onChange={event => setStarts(event.target.value)} />
        </Field>}
        <Field label="Previsão de término (Brasília)" required>
          <input type="datetime-local" required value={ends} onChange={event => setEnds(event.target.value)} />
        </Field>
        <Field label="Mensagem aos usuários">
          <textarea maxLength={500} value={message} onChange={event => setMessage(event.target.value)} />
        </Field>
        {error && <Alert inline kind="error">{error.message}</Alert>}
        {conflicts && <ul>{conflicts.map(item => <li key={item.code}>
          {item.code} · {item.player} · {item.console} · {maintenanceDate(item.starts_at)} a {maintenanceDate(item.blocked_until)}
        </li>)}</ul>}
        <button className="btn primary" disabled={busy} type="submit">{busy ? 'Salvando…' : 'Revisar período'}</button>
      </form>
    </Modal>}
    {dialog}
  </section>;
}
