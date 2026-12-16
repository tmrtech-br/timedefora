'use client';
import Link from 'next/link';
import { useEffect, useRef, useState, type ChangeEvent } from 'react';
import { Alert, Field, Modal } from '@/components/ui';
import { del, safeErrorMessage, type ApiError } from '@/lib/api';
import cards from '@/components/ResponsiveTable.module.css';

/** Nomes dos campos da API em português (para mensagens de validação). */
export const FIELD_LABELS: Record<string, string> = {
  starts_at: 'Início', ends_at: 'Fim', console_id: 'Console', game_id: 'Jogo', reason: 'Motivo/justificativa', name: 'Nome', code: 'Código',
  title: 'Título', slug: 'Slug', minutes: 'Minutos', price_cents: 'Preço', valid_from: 'Válido de', valid_until: 'Válido até', occurrences: 'Ocorrências',
  discount_value: 'Desconto', discount_type: 'Tipo de desconto', email: 'E-mail', username: 'Nome de usuário', full_name: 'Nome completo',
  channel_name: 'Nome do canal', external_url: 'URL', provider: 'Plataforma', version: 'Versão', body: 'Texto', subject: 'Assunto', value: 'Valor',
  host_name: 'Host', endpoint_url: 'Endpoint', platform_code: 'Plataforma', model: 'Modelo', serial: 'Série', location: 'Localização', method: 'Método',
  agent_id: 'Agente', manufacturer: 'Fabricante', device_identifier: 'Device ID', input_port: 'Entrada', identifier: 'Identificador', adapter_type: 'Tipo',
  max_redemptions: 'Limite total', per_user_limit: 'Limite por usuário', compensation: 'Compensação', compensation_notes: 'Observações',
  platform_codes: 'Plataformas', min_minutes: 'Duração mínima', max_minutes: 'Duração máxima', description: 'Descrição', kind: 'Tipo',
  short_description: 'Frase de destaque', cover_url: 'Capa (URL)', banner_url: 'Banner (URL)', trailer_url: 'Trailer (URL)',
  trailer_licensed: 'Trailer licenciado', age_rating: 'Classificação etária', release_date: 'Lançamento', requirements: 'Requisitos',
  status: 'Status', featured_manual: 'Destaque manual na home', featured_rank: 'Ordem de destaque',
  image_rights_notes: 'Direitos de imagem / observações', stream_rights_allowed: 'Transmissão pública autorizada',
  is_coming_soon: 'Em breve (vitrine)', genres: 'Gêneros',
  internal_host: 'IP ou nome de rede do console', console_identifier: 'Identificação do console',
  date_from: 'Data inicial', date_to: 'Data final', amount_cents: 'Valor',
  endpoint: 'Endpoint', system_prompt: 'Prompt de sistema', api_key: 'Chave de API',
  retention_days: 'Retenção de conversas', daily_message_limit: 'Limite diário por usuário',
};

/** Validação no navegador: interrompe a ação com uma mensagem clara (exibida pelo useAction). */
export function need(ok: unknown, message: string): asserts ok {
  if (!ok) throw new Error(message);
}

/** Agora, no formato do <input type="datetime-local"> (horário de Fortaleza). */
export const nowLocalInput = () => new Date(Date.now() - 3 * 3600 * 1000).toISOString().slice(0, 16);

export function useAction() {
  const [msg, setMsg] = useState<{ k: 'ok' | 'error'; t: string; extra?: unknown; code?: string } | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!msg || msg.code === 'owner_terms_outdated') return;
    const timer = window.setTimeout(() => setMsg(null), msg.k === 'error' ? 12000 : 6500);
    return () => window.clearTimeout(timer);
  }, [msg]);
  async function run<T>(fn: () => Promise<T>, ok?: string): Promise<T | undefined> {
    setBusy(true); setMsg(null);
    try { const r = await fn(); if (ok) setMsg({ k: 'ok', t: ok }); return r; }
    catch (e) {
      const a = e as Partial<ApiError>;
      const fields = a.fields && Object.keys(a.fields).length
        ? ' Corrija: ' + Object.entries(a.fields).map(([k, v]) => `${FIELD_LABELS[k] || k} (${String(v).replace(/^Valor inválido\.?$/, 'valor inválido ou não preenchido').replace(/^Campo obrigatório\.?$/, 'obrigatório')})`).join(' · ') + '.' : '';
      setMsg({ k: 'error', t: safeErrorMessage(e) + fields, extra: a.data, code: a.code });
    } finally { setBusy(false); }
  }
  const view = msg ? <Alert key={msg.t} kind={msg.k} inline={msg.code === 'owner_terms_outdated'}><div>{msg.t}
    {msg.code === 'owner_terms_outdated' && <Link className="btn primary sm" href="/proprietario/termos">Ler e aceitar termos</Link>}
    {Array.isArray((msg.extra as { reservations?: unknown[] })?.reservations) &&
    <ul>{((msg.extra as { reservations: { code: string; starts_at: string }[] }).reservations).map((r) => <li key={r.code}>{r.code} — {new Date(r.starts_at).toLocaleString('pt-BR', { timeZone: 'America/Fortaleza' })}</li>)}</ul>}</div></Alert> : null;
  return { run, msg: view, busy };
}

export function ScrollableDataGrid<T extends Record<string, unknown>>({ rows, cols, empty = 'Nenhum registro encontrado.', error, limit = 10, mobileCards = true }: {
  rows: T[] | null; cols: [string, (r: T) => React.ReactNode][]; empty?: string; error?: string; limit?: number; mobileCards?: boolean }) {
  const viewport = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const container = viewport.current;
    const header = container?.querySelector('thead');
    const last = container?.querySelector(`tbody tr:nth-child(${limit})`);
    if (!container || !header || !last || !rows || rows.length <= limit) {
      container?.style.removeProperty('max-height');
      return;
    }
    const measure = () => {
      container.style.maxHeight = `${Math.ceil(last.getBoundingClientRect().bottom - container.getBoundingClientRect().top + container.scrollTop)}px`;
    };
    const observer = new ResizeObserver(measure);
    observer.observe(container.querySelector('table')!);
    Array.from(container.querySelectorAll('tbody tr')).slice(0, limit).forEach((row) => observer.observe(row));
    observer.observe(header);
    measure();
    return () => observer.disconnect();
  }, [rows, limit]);
  if (error) return <Alert inline kind="error">{safeErrorMessage(error)}</Alert>;
  if (!rows) return <div className="skeleton" role="status" aria-label="Carregando registros" style={{ height: 120 }} />;
  if (!rows.length) return <div className="empty">{empty}</div>;
  return (
    <div className={`table-wrap scrollable-grid${mobileCards ? ` ${cards.cards}` : ''}`} data-limited={rows.length > limit} ref={viewport} tabIndex={rows.length > limit ? 0 : undefined} aria-label={rows.length > limit ? 'Tabela com rolagem' : undefined}><table className="table" role="table"><thead><tr>{cols.map(([h]) => <th key={h}>{h || <span className="sr-only">Ações</span>}</th>)}</tr></thead>
      <tbody>{rows.map((r, i) => <tr key={String(r.id ?? i)} role="row">{cols.map(([h, f]) => {
        // no celular cada célula leva o nome da coluna; as de ação ocupam a linha toda, sem rótulo
        const action = h === '' || h === 'Ações';
        return <td key={h} role="cell" data-label={action ? undefined : h} className={action ? cards.actions : undefined}>{f(r)}</td>;
      })}</tr>)}</tbody></table></div>
  );
}

export const DataTable = ScrollableDataGrid;

const DROPDOWN_LOADING_VALUE = '__dropdown_action_loading__';

export type DropdownActionItem = {
  id: string;
  label: string;
  execute: () => void | Promise<unknown>;
  disabled?: boolean;
};

export function DropdownActions({
  actions,
  disabled,
  loading = false,
  loadingLabel = 'Executando…',
  placeholder = 'Selecione uma ação',
  label = 'Selecionar ação',
}: {
  actions: DropdownActionItem[];
  disabled?: boolean;
  loading?: boolean;
  loadingLabel?: string;
  placeholder?: string;
  label?: string;
}) {
  const [running, setRunning] = useState(false);
  const inFlightRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  const isLoading = running || loading;
  const isDisabled = Boolean(disabled || isLoading);

  function handleChange(event: ChangeEvent<HTMLSelectElement>) {
    const nextId = event.target.value;
    if (event.currentTarget) event.currentTarget.value = '';
    if (!nextId || isDisabled || inFlightRef.current) return;

    const action = actions.find((item) => item.id === nextId && !item.disabled);
    if (!action) return;

    inFlightRef.current = true;
    try {
      const result = action.execute();
      if (result && typeof (result as PromiseLike<unknown>).then === 'function') {
        setRunning(true);
        Promise.resolve(result)
          .catch(() => { /* erros tratados pelo fluxo da ação */ })
          .finally(() => {
            inFlightRef.current = false;
            if (mountedRef.current) setRunning(false);
          });
      } else {
        inFlightRef.current = false;
      }
    } catch {
      inFlightRef.current = false;
      if (mountedRef.current) setRunning(false);
    }
  }

  return (
    <div className={`dropdown-actions${isLoading ? ' is-loading' : ''}`}>
      <select
        className={`btn sm dropdown-actions-select${isLoading ? ' is-loading' : ''}`}
        aria-label={label}
        aria-busy={isLoading || undefined}
        value={isLoading ? DROPDOWN_LOADING_VALUE : ''}
        disabled={isDisabled}
        onChange={handleChange}
      >
        <option value="">{placeholder}</option>
        {isLoading && <option value={DROPDOWN_LOADING_VALUE} disabled>{loadingLabel}</option>}
        {actions.map((action) => (
          <option key={action.id} value={action.id} disabled={action.disabled}>
            {action.label}
          </option>
        ))}
      </select>
      {isLoading && (
        <span className="dropdown-actions-indicator" role="status" aria-live="polite" aria-label={loadingLabel}>
          <span className="dropdown-actions-spinner spin" aria-hidden="true" />
        </span>
      )}
    </div>
  );
}

/** Lista suspensa com marcação múltipla (aparência de <select>, sem caixa com rolagem). */
export function MultiSelect({ options, value, onChange, placeholder = 'Selecione', label }: {
  options: { value: string; label: string }[]; value: string[]; onChange: (v: string[]) => void; placeholder?: string; label?: string }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', close); document.addEventListener('keydown', esc);
    return () => { document.removeEventListener('mousedown', close); document.removeEventListener('keydown', esc); };
  }, [open]);
  const text = options.filter((o) => value.includes(o.value)).map((o) => o.label).join(', ');
  return (
    <div className="multi-select" ref={ref}>
      <button type="button" className="multi-select-btn" aria-haspopup="listbox" aria-expanded={open} aria-label={label} onClick={() => setOpen(!open)}>
        <span className={text ? '' : 'dim'}>{text || placeholder}</span>
      </button>
      {open && (
        <div className="multi-select-menu" role="listbox" aria-multiselectable="true">
          {options.map((o) => (
            <label key={o.value} className="multi-select-opt" role="option" aria-selected={value.includes(o.value)}>
              <input type="checkbox" checked={value.includes(o.value)}
                onChange={(e) => onChange(e.target.checked ? [...value, o.value] : value.filter((x) => x !== o.value))} />{o.label}
            </label>))}
        </div>)}
    </div>
  );
}

type AskOpts = { title: string; label: string; message?: React.ReactNode; confirm?: string; danger?: boolean; minLength?: number;
  defaultValue?: string; placeholder?: string; inputMode?: 'text' | 'decimal'; validate?: (v: string) => string | null };

/** Diálogo do sistema para pedir um texto (motivo, observação, valor) — substitui o prompt() do navegador.
 *  Uso: const [ask, askDialog] = useAsk(); const motivo = await ask({...}); if (motivo === null) return; e renderize {askDialog}. */
export function useAsk(): [(o: AskOpts) => Promise<string | null>, React.ReactNode] {
  const [state, setState] = useState<{ o: AskOpts; resolve: (v: string | null) => void } | null>(null);
  const [value, setValue] = useState('');
  const [err, setErr] = useState('');
  const ask = (o: AskOpts) => new Promise<string | null>((resolve) => { setValue(o.defaultValue || ''); setErr(''); setState({ o, resolve }); });
  const close = (v: string | null) => { state?.resolve(v); setState(null); };
  const submit = () => {
    if (!state) return;
    const v = value.trim(), min = state.o.minLength ?? 3;
    if (v.length < min) { setErr(min <= 1 ? 'Preencha este campo.' : `Escreva pelo menos ${min} caracteres (fica registrado na auditoria).`); return; }
    const custom = state.o.validate?.(v);
    if (custom) { setErr(custom); return; }
    close(v);
  };
  const dialog = state ? (
    <Modal title={state.o.title} onClose={() => close(null)}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        {state.o.message && <div className="small muted">{state.o.message}</div>}
        <Field label={state.o.label} required error={err || undefined}>
          {state.o.inputMode === 'decimal'
            ? <input autoFocus inputMode="decimal" value={value} placeholder={state.o.placeholder} onChange={(e) => setValue(e.target.value)} />
            : <textarea autoFocus rows={3} maxLength={500} value={value} placeholder={state.o.placeholder} onChange={(e) => setValue(e.target.value)} />}
        </Field>
        <div className="row">
          <button type="submit" className={`btn ${state.o.danger ? 'danger' : 'primary'}`}>{state.o.confirm || 'Confirmar'}</button>
          <button type="button" className="btn" onClick={() => close(null)}>Voltar</button>
        </div>
      </form>
    </Modal>) : null;
  return [ask, dialog];
}

export function useDelete() {
  const [ask, dialog] = useAsk();
  async function remove(path: string, title: string, perform: (request: () => Promise<unknown>) => void, message?: string) {
    const reason = await ask({ title, label: 'Motivo da exclusão', message, danger: true, confirm: 'Excluir' });
    if (reason) perform(() => del(path, { reason }));
  }
  return { remove, dialog };
}

export function NewRecord({ title, children, editingTitle, onClose, wide = false }: { title: string; editingTitle?: string; onClose?: () => void; wide?: boolean; children: (close: () => void) => React.ReactNode }) {
  const [open, setOpen] = useState(false);
  const close = () => { setOpen(false); onClose?.(); };
  return <>
    <div><button type="button" className="btn" onClick={() => setOpen(true)}>Novo cadastro</button></div>
    {(open || editingTitle) && <Modal title={editingTitle ?? title} onClose={close} compact={!wide}><div className="stack">{children(close)}</div></Modal>}
  </>;
}

/** Confirmação "sim/não" no padrão do site (substitui o confirm() do navegador). */
type ConfirmOptions = { title: string; message: React.ReactNode; confirm?: string; danger?: boolean; compact?: boolean };

export function ConfirmDialog({ options, onClose }: { options: ConfirmOptions; onClose: (confirmed: boolean) => void }) {
  return <Modal title={options.title} compact={options.compact} onClose={() => onClose(false)}>
    <div className="stack">
      <div className="small muted">{options.message}</div>
      <div className="row">
        <button type="button" className={`btn ${options.danger ? 'danger' : 'primary'}`} onClick={() => onClose(true)}>{options.confirm || 'Confirmar'}</button>
        <button type="button" className="btn" onClick={() => onClose(false)}>Voltar</button>
      </div>
    </div>
  </Modal>;
}

export function useConfirm(): [(o: ConfirmOptions) => Promise<boolean>, React.ReactNode] {
  const [state, setState] = useState<{ o: ConfirmOptions; resolve: (v: boolean) => void } | null>(null);
  const ask = (o: ConfirmOptions) => new Promise<boolean>((resolve) => setState({ o, resolve }));
  const close = (v: boolean) => { state?.resolve(v); setState(null); };
  const dialog = state ? <ConfirmDialog options={state.o} onClose={close} /> : null;
  return [ask, dialog];
}

export const toLocalInput = (iso?: string | null) => iso ? new Date(new Date(iso).getTime() - 3 * 3600 * 1000).toISOString().slice(0, 16) : '';
export const fromLocalInput = (v: string) => (v ? new Date(v + ':00-03:00').toISOString() : null);
