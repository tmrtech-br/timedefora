'use client';
import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { BusyOverlay } from '@/components/busy/Busy';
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
  return { run, msg: view, busy, clear: () => setMsg(null) };
}

export type GridSort = { key: string; direction: 'asc' | 'desc' };
const compareBy = (key: string) => (a: Record<string, unknown>, b: Record<string, unknown>) =>
  String(a[key] ?? '').localeCompare(String(b[key] ?? ''), 'pt-BR', { numeric: true, sensitivity: 'base' });

export function sortRows<T extends Record<string, unknown>>(rows: T[], sort: GridSort) {
  return [...rows].sort((a, b) => compareBy(sort.key)(a, b) * (sort.direction === 'asc' ? 1 : -1));
}

export function ScrollableDataGrid<T extends Record<string, unknown>>({ rows: source, cols, empty = 'Nenhum registro encontrado.', error, limit = 10, mobileCards = true, sort, onSort }: {
  /** A8: coluna com terceiro item (o campo) pode ser ordenada quando há `onSort`; `sort` ordena as linhas
   *  aqui mesmo, a não ser que o servidor já as entregue em ordem (`onSort.server`). */
  sort?: GridSort; onSort?: ((next: GridSort) => void) & { server?: boolean };
  rows: T[] | null; cols: [string, (r: T) => React.ReactNode, string?][]; empty?: string; error?: string; limit?: number;
  /** 'tablet': vira cartões também no tablet (card 503, A6 e A7). */
  mobileCards?: boolean | 'tablet' }) {
  const viewport = useRef<HTMLDivElement>(null);
  const rows = source && sort && !onSort?.server ? sortRows(source, sort) : source;
  const sortable = onSort ? cols.filter((c) => c[2]) : [];
  const choose = (key: string) => onSort?.({ key, direction: sort?.key === key && sort.direction === 'asc' ? 'desc' : 'asc' });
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
  }, [source, sort?.key, sort?.direction, limit]);
  if (error) return <Alert inline kind="error">{safeErrorMessage(error)}</Alert>;
  if (!rows) return <div className="skeleton" role="status" aria-label="Carregando registros" style={{ height: 120 }} />;
  if (!rows.length) return <div className="empty">{empty}</div>;
  return (<>
    {sortable.length > 0 && <div className={`grid-sort${mobileCards === 'tablet' ? ' tablet' : ''}`}>
      <label className="field">Ordenar por<select aria-label="Ordenar por" value={sort ? `${sort.key}:${sort.direction}` : ''} onChange={(e) => { const [key, direction] = e.target.value.split(':'); onSort?.({ key, direction: direction as GridSort['direction'] }); }}>
        {!sort && <option value="">Padrão</option>}
        {sortable.flatMap(([h, , key]) => [<option key={`${key}:asc`} value={`${key}:asc`}>{h} (crescente)</option>, <option key={`${key}:desc`} value={`${key}:desc`}>{h} (decrescente)</option>])}
      </select></label>
    </div>}
    <div className={`table-wrap scrollable-grid${mobileCards ? ` ${mobileCards === 'tablet' ? cards.tabletCards : cards.cards}` : ''}`} data-limited={rows.length > limit} ref={viewport} tabIndex={rows.length > limit ? 0 : undefined} aria-label={rows.length > limit ? 'Tabela com rolagem' : undefined}><table className="table" role="table"><thead><tr>{cols.map(([h, , key]) => <th key={h} aria-sort={key && sort?.key === key ? (sort.direction === 'asc' ? 'ascending' : 'descending') : undefined}>{key && onSort
        ? <button type="button" className="grid-sort-head" onClick={() => choose(key)}>{h}<span aria-hidden="true">{sort?.key === key ? (sort.direction === 'asc' ? ' ▲' : ' ▼') : ' ↕'}</span></button>
        : h || <span className="sr-only">Ações</span>}</th>)}</tr></thead>
      <tbody>{rows.map((r, i) => <tr key={String(r.id ?? i)} role="row">{cols.map(([h, f]) => {
        // no celular cada célula leva o nome da coluna; as de ação ocupam a linha toda, sem rótulo
        const action = h === '' || h === 'Ações';
        return <td key={h} role="cell" data-label={action ? undefined : h} className={action ? cards.actions : undefined}>{f(r)}</td>;
      })}</tr>)}</tbody></table></div>
  </>);
}

export const DataTable = ScrollableDataGrid;

/** Card 503 (A5, A9): contagem e páginas embaixo da lista. */
/** Barra única de filtros do painel: campos com a mesma altura e a mesma base. Com `onSubmit` vira formulário. */
export function FilterBar({ children, onSubmit }: { children: React.ReactNode; onSubmit?: (e: React.FormEvent) => void }) {
  return onSubmit
    ? <form className="viz-filterbar admin-filters" noValidate onSubmit={onSubmit}>{children}</form>
    : <div className="viz-filterbar admin-filters">{children}</div>;
}

export function Pager({ list }: { list: { total: number; page: number; pageSize: number; setPage: (page: number) => void; capped: boolean } }) {
  const { total, page, pageSize, setPage, capped } = list;
  if (!total && !capped) return null;
  const last = Math.ceil(total / pageSize) - 1;
  return <nav className="pager" aria-label="Páginas da lista">
    {total > 0 && <span className="small muted" role="status">Mostrando {page * pageSize + 1}–{Math.min(total, (page + 1) * pageSize)} de {total}{capped ? ' mais recentes' : ''}</span>}
    {last > 0 && <span className="row">
      <button type="button" className="btn sm" disabled={page === 0} onClick={() => setPage(page - 1)}>Anterior</button>
      <button type="button" className="btn sm" disabled={page >= last} onClick={() => setPage(page + 1)}>Próxima</button>
    </span>}
    {capped && <span className="small muted pager-note">Há registros mais antigos fora desta lista: use os filtros para encontrá-los.</span>}
  </nav>;
}

export type DropdownActionItem = {
  id: string;
  label: string;
  disabled?: boolean;
  /** Ação destrutiva: separada das demais por uma linha. */
  danger?: boolean;
} & ({ execute: () => void | Promise<unknown>; href?: never; target?: never; rel?: never }
  | { href: string; execute?: never; target?: string; rel?: string });

export function DropdownActions({ actions, disabled, loading = false, loadingLabel = 'Executando…', label = 'Ações', placeholder }: {
  actions: DropdownActionItem[];
  disabled?: boolean;
  loading?: boolean;
  loadingLabel?: string;
  label?: string;
  placeholder?: string;
}) {
  const [running, setRunning] = useState(false);
  const [position, setPosition] = useState<{ top: number; left: number; maxHeight: number } | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const inFlightRef = useRef(false);
  const mountedRef = useRef(true);
  const restoreFocusRef = useRef(false);
  const isLoading = running || loading;
  const isDisabled = Boolean(disabled || isLoading);
  // Card 506: o giro dura ao menos 300 ms para não piscar. Só o desenho espera; a ação e o botão são liberados na hora.
  const [lingering, setLingering] = useState(false);
  const spinStart = useRef(0);

  useEffect(() => {
    if (isLoading) { spinStart.current = Date.now(); setLingering(true); return; }
    if (!spinStart.current) return;
    const timer = window.setTimeout(() => setLingering(false), Math.max(0, 300 - (Date.now() - spinStart.current)));
    return () => window.clearTimeout(timer);
  }, [isLoading]);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    if (!isLoading && restoreFocusRef.current) {
      restoreFocusRef.current = false;
      if (document.activeElement === document.body) trigger.current?.focus({ preventScroll: true });
    }
  }, [isLoading]);

  function measurePosition() {
    const rect = trigger.current?.getBoundingClientRect();
    if (!rect || rect.bottom <= 0 || rect.top >= window.innerHeight) return null;
    const grid = trigger.current?.closest('.table-wrap');
    if (grid) {
      const bounds = grid.getBoundingClientRect();
      if (rect.bottom <= bounds.top || rect.top >= bounds.bottom || rect.right <= bounds.left || rect.left >= bounds.right) return null;
    }
    const width = Math.min(240, window.innerWidth - 16);
    const below = Math.max(0, window.innerHeight - rect.bottom - 12);
    const above = Math.max(0, rect.top - 12);
    const desired = actions.length * 44 + 16;
    const opensAbove = below < desired && above > below;
    const height = Math.min(desired, opensAbove ? above : below);
    if (height <= 0) return null;
    return { left: Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8)), top: opensAbove ? rect.top - height - 4 : rect.bottom + 4, maxHeight: height };
  }

  useEffect(() => {
    if (!position) return;
    const focusFirst = window.setTimeout(() => menu.current?.querySelector<HTMLElement>('[role="menuitem"]:not(:disabled):not([aria-disabled="true"])')?.focus({ preventScroll: true }), 0);
    const dismiss = (event: PointerEvent) => {
      if (!trigger.current?.contains(event.target as Node) && !menu.current?.contains(event.target as Node)) setPosition(null);
    };
    const reposition = (event: Event) => {
      if (event.type === 'scroll' && event.target instanceof Node && menu.current?.contains(event.target)) return;
      setPosition(measurePosition());
    };
    document.addEventListener('pointerdown', dismiss);
    window.addEventListener('scroll', reposition, true);
    window.addEventListener('resize', reposition);
    return () => {
      window.clearTimeout(focusFirst);
      document.removeEventListener('pointerdown', dismiss);
      window.removeEventListener('scroll', reposition, true);
      window.removeEventListener('resize', reposition);
    };
  }, [Boolean(position), actions.length]);

  function execute(action: DropdownActionItem) {
    if (isDisabled || inFlightRef.current || action.disabled || !action.execute) return;
    setPosition(null);
    trigger.current?.focus({ preventScroll: true });
    inFlightRef.current = true;
    try {
      const result = action.execute();
      if (result && typeof (result as PromiseLike<unknown>).then === 'function') {
        restoreFocusRef.current = true;
        setRunning(true);
        Promise.resolve(result).catch(() => { /* erros tratados pelo fluxo da ação */ }).finally(() => {
          inFlightRef.current = false;
          if (mountedRef.current) setRunning(false);
        });
      } else inFlightRef.current = false;
    } catch {
      inFlightRef.current = false;
      if (mountedRef.current) setRunning(false);
    }
  }

  function openMenu() {
    if (position) { setPosition(null); return; }
    setPosition(measurePosition());
  }

  const showingSpinner = isLoading || lingering;

  return <div className={`dropdown-actions${showingSpinner ? ' is-loading' : ''}`}>
    <button ref={trigger} type="button" className="btn sm dropdown-actions-trigger" aria-label={label} aria-haspopup="menu" aria-expanded={Boolean(position)} aria-busy={isLoading || undefined} disabled={isDisabled} onClick={openMenu} onKeyDown={(event) => { if (event.key === 'Escape' && position) { event.preventDefault(); setPosition(null); trigger.current?.focus({ preventScroll: true }); } else if (event.key === 'Tab' && position) setPosition(null); }}><span className="dropdown-actions-label" aria-hidden={placeholder ? undefined : 'true'}>{placeholder ? placeholder : '•••'}</span></button>
    {showingSpinner && <span className="dropdown-actions-indicator" role="status" aria-live="polite" aria-label={loadingLabel}><span className="dropdown-actions-spinner spin" aria-hidden="true" /></span>}
    {position && createPortal(<div ref={menu} className="dropdown-actions-menu" role="menu" style={{ top: position.top, left: position.left, maxHeight: position.maxHeight }} onKeyDown={(event) => {
      if (event.key === 'Escape') { event.preventDefault(); setPosition(null); trigger.current?.focus(); }
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp' || event.key === 'Home' || event.key === 'End') {
        event.preventDefault();
        const items = Array.from(menu.current?.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled):not([aria-disabled="true"])') ?? []);
        if (!items.length) return;
        const current = items.indexOf(document.activeElement as HTMLElement);
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 : (current + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        items[next].focus({ preventScroll: true });
        const container = menu.current;
        if (container) {
          const outer = container.getBoundingClientRect();
          const inner = items[next].getBoundingClientRect();
          if (inner.bottom > outer.bottom) container.scrollTop += inner.bottom - outer.bottom;
          else if (inner.top < outer.top) container.scrollTop -= outer.top - inner.top;
        }
      }
      if (event.key === 'Tab') {
        event.preventDefault();
        const root = trigger.current?.closest('dialog[open]') ?? document;
        const candidates = Array.from(root.querySelectorAll<HTMLElement>('a[href], button, input, select, textarea, [tabindex]')).filter((node) =>
          node.tabIndex >= 0 && !node.matches(':disabled') && !node.closest('[inert], [aria-hidden="true"]') && getComputedStyle(node).visibility !== 'hidden' && node.getClientRects().length > 0 && !menu.current?.contains(node));
        candidates.sort((a, b) => (a.tabIndex || Number.MAX_SAFE_INTEGER) - (b.tabIndex || Number.MAX_SAFE_INTEGER));
        const index = candidates.indexOf(trigger.current!);
        const next = candidates[index + (event.shiftKey ? -1 : 1)] ?? (root instanceof HTMLDialogElement ? candidates[event.shiftKey ? candidates.length - 1 : 0] : null);
        setPosition(null);
        (next ?? trigger.current)?.focus({ preventScroll: true });
      }
    }}>{actions.map((action) => action.href ? <a key={action.id} role="menuitem" href={action.disabled ? undefined : action.href} target={action.target} rel={action.rel} aria-disabled={action.disabled || undefined} onClick={(event) => { if (action.disabled) event.preventDefault(); else setPosition(null); }}>{action.label}</a> : <button key={action.id} type="button" role="menuitem" className={action.danger ? 'menu-danger' : undefined} disabled={action.disabled} onClick={() => execute(action)}>{action.label}</button>)}</div>, trigger.current?.closest('dialog[open]') ?? document.body)}
  </div>;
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
  defaultValue?: string; placeholder?: string; inputMode?: 'text' | 'decimal'; validate?: (v: string) => string | null; compact?: boolean };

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
    <Modal title={state.o.title} compact={state.o.compact} onClose={() => close(null)}>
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
  // Conta os DELETE em andamento: uma resposta não apaga o aviso de outra exclusão.
  const [deleting, setDeleting] = useState(0);
  async function remove(path: string, title: string, perform: (request: () => Promise<unknown>) => void, message?: string) {
    const reason = await ask({ title, label: 'Motivo da exclusão', message, danger: true, confirm: 'Excluir' });
    if (reason) perform(() => {
      setDeleting((n) => n + 1);
      return del(path, { reason }).finally(() => setDeleting((n) => n - 1));
    });
  }
  return { remove, dialog: <>{dialog}<BusyOverlay active={deleting > 0} level={2} title="Exclusão" message="Excluindo…" /></> };
}

export function NewRecord({ title, children, editingTitle, onClose, wide = false, primary = false, intro }: { title: string; editingTitle?: string; onClose?: () => void; wide?: boolean; primary?: boolean; children: (close: () => void) => React.ReactNode;
  /** Janela exibida a cada "Novo cadastro", antes do formulário. */
  intro?: (accept: () => void, cancel: () => void) => React.ReactNode }) {
  const [open, setOpen] = useState(false);
  const [accepted, setAccepted] = useState(false);
  const close = () => { setOpen(false); setAccepted(false); onClose?.(); };
  return <>
    <div><button type="button" className={primary ? 'btn primary' : 'btn'} onClick={() => setOpen(true)}>Novo cadastro</button></div>
    {open && !editingTitle && intro && !accepted
      ? intro(() => setAccepted(true), close)
      : (open || editingTitle) && <Modal title={editingTitle ?? title} onClose={close} compact={!wide}><div className="stack">{children(close)}</div></Modal>}
  </>;
}

/** Confirmação "sim/não" no padrão do site (substitui o confirm() do navegador). */
type ConfirmOptions = { title: string; message: React.ReactNode; confirm?: string; danger?: boolean; compact?: boolean;
  /** Sem "Fechar": só as ações da confirmação; Esc e clique fora equivalem a "Voltar". */
  noClose?: boolean };

export function ConfirmDialog({ options, onClose }: { options: ConfirmOptions; onClose: (confirmed: boolean) => void }) {
  return <Modal title={options.title} compact={options.compact} onClose={() => onClose(false)}
    showCloseButton={!options.noClose} allowEscape={options.noClose} closeOnBackdrop={options.noClose}>
    <div className="stack">
      <div className="small muted">{options.message}</div>
      <div className="row">
        <button type="button" className={`btn ${options.danger ? 'danger' : 'primary'}`} onClick={() => onClose(true)}>{options.confirm || 'Confirmar'}</button>
        <button type="button" className="btn" data-autofocus={options.noClose || undefined} onClick={() => onClose(false)}>Voltar</button>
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
