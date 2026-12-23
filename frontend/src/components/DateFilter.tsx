'use client';
import { FieldHelp } from '@/components/ui';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { CalendarDays, ChevronLeft, ChevronRight } from 'lucide-react';

const MONTHS = ['Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho', 'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro'];
const weekdays = ['Dom', 'Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb'];

/** yyyy-mm-dd → dd/mm/aaaa */
const display = (iso: string) => (iso ? iso.split('-').reverse().join('/') : '');
/** Aplica a máscara dd/mm/aaaa enquanto o usuário digita. */
function mask(raw: string) {
  const digits = raw.replace(/\D/g, '').slice(0, 8);
  return [digits.slice(0, 2), digits.slice(2, 4), digits.slice(4)].filter(Boolean).join('/');
}
/** dd/mm/aaaa → yyyy-mm-dd, ou null se a data não existe. */
function parse(text: string) {
  const match = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(text);
  if (!match) return null;
  const [, d, m, y] = match;
  const date = new Date(Number(y), Number(m) - 1, Number(d));
  if (date.getFullYear() !== Number(y) || date.getMonth() !== Number(m) - 1 || date.getDate() !== Number(d)) return null;
  return `${y}-${m}-${d}`;
}

/** Campo de data: digitável (dd/mm/aaaa) ou escolhida no calendário, com troca rápida de mês e ano. */
export default function DateFilter({ label, value, onChange, min, max, isDateDisabled, disabled = false, onProblem, required = false, help }: {
  required?: boolean; help?: string;
  /** Para quem grava a data (ex.: pagamento): o texto recusado fica no campo, em vez de voltar ao último valor
   *  aceito, e o motivo é informado aqui ('' = sem problema) para o envio ser bloqueado. */
  onProblem?: (problem: string) => void;
  label: string; value: string; onChange: (value: string) => void; min?: string; max?: string; isDateDisabled?: (date: string) => boolean; disabled?: boolean;
}) {
  const container = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const calendar = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [month, setMonth] = useState(() => new Date());
  const [text, setText] = useState(display(value));
  const [error, setError] = useState('');
  useEffect(() => { setText(display(value)); setError(''); }, [value]);
  const year = month.getFullYear();
  const index = month.getMonth();
  const offset = new Date(year, index, 1).getDay();
  const last = new Date(year, index + 1, 0).getDate();
  const thisYear = new Date().getFullYear();
  const firstYear = Math.min(min ? Number(min.slice(0, 4)) : thisYear - 100, year, value ? Number(value.slice(0, 4)) : year);
  const lastYear = Math.max(max ? Number(max.slice(0, 4)) : thisYear + 10, year);
  const blocked = (iso: string) => Boolean((min && iso < min) || (max && iso > max) || isDateDisabled?.(iso));

  useLayoutEffect(() => {
    const popup = calendar.current;
    const anchor = container.current?.querySelector<HTMLElement>('.date-input');
    if (!open || disabled || !popup || !anchor) return;
    popup.showPopover();
    function position() {
      if (!popup || !anchor) return;
      const rect = anchor.getBoundingClientRect();
      const { clientWidth, clientHeight } = document.documentElement;
      const left = Math.max(8, Math.min(rect.left, clientWidth - popup.offsetWidth - 8));
      const below = rect.bottom + 6;
      const above = rect.top - popup.offsetHeight - 6;
      const preferredTop = below + popup.offsetHeight <= clientHeight - 8 ? below : above >= 8 ? above : below;
      popup.style.left = `${left}px`;
      popup.style.top = `${Math.max(8, Math.min(preferredTop, clientHeight - popup.offsetHeight - 8))}px`;
    }
    const close = (e: PointerEvent) => {
      if (!container.current?.contains(e.target as Node)) setOpen(false);
    };
    position();
    const observer = new ResizeObserver(position);
    observer.observe(popup);
    window.addEventListener('resize', position);
    window.addEventListener('scroll', position, true);
    window.addEventListener('pointerdown', close);
    return () => {
      observer.disconnect();
      if (popup.matches(':popover-open')) popup.hidePopover();
      window.removeEventListener('resize', position);
      window.removeEventListener('scroll', position, true);
      window.removeEventListener('pointerdown', close);
    };
  }, [open, disabled]);

  function close() {
    setOpen(false);
    trigger.current?.focus();
  }
  function pick(iso: string) {
    setText(display(iso)); setError('');
    onProblem?.('');
    onChange(iso);
  }
  function typed(raw: string) {
    const next = mask(raw);
    setText(next);
    if (!next) { setError(''); onProblem?.(''); if (value) onChange(''); return; }
    if (next.length < 10) { setError(''); onProblem?.('Data incompleta (dd/mm/aaaa)'); return; }
    const iso = parse(next);
    const problem = !iso ? 'Data inválida'
      : !blocked(iso) ? '' : min && iso < min ? `A partir de ${display(min)}` : max && iso > max ? `Até ${display(max)}` : 'Data indisponível';
    setError(problem);
    onProblem?.(problem);
    if (!iso || problem) return;
    setMonth(new Date(iso + 'T12:00:00'));
    if (iso !== value) onChange(iso);
  }
  function blur() {
    // Data incompleta ou inválida volta para o último valor aceito, salvo quando quem usa precisa barrar o envio.
    if (!text || (text.length === 10 && !error)) return;
    if (onProblem) { if (text.length < 10) setError('Data incompleta (dd/mm/aaaa)'); return; }
    setText(display(value)); setError('');
  }

  return <div className={`field date-filter${error ? ' invalid' : ''}`} ref={container} onKeyDown={(e) => {
    if (open && e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
  }}>
    <span>{label}{required && <span className="req" aria-hidden> *</span>}{help && <FieldHelp text={help} />}</span>
    <div className={`date-input${disabled ? ' disabled' : ''}`}>
      <input ref={input} type="text" inputMode="numeric" autoComplete="off" placeholder="dd/mm/aaaa" maxLength={10} aria-label={label}
        aria-invalid={!!error} disabled={disabled} value={text} onChange={(e) => typed(e.target.value)} onBlur={blur}
        onKeyDown={(e) => { if (e.key === 'ArrowDown' && e.altKey) { e.preventDefault(); setOpen(true); } }} />
      <button type="button" ref={trigger} className="date-input-toggle" aria-label={`Abrir calendário · ${label}`} aria-expanded={open && !disabled} disabled={disabled}
        onClick={() => {
          if (!open) setMonth(value || min ? new Date((value || min) + 'T12:00:00') : new Date());
          setOpen(!open);
        }}><CalendarDays size={17} aria-hidden /></button>
    </div>
    {error && <span className="err" role="alert">{error}</span>}
    {open && !disabled && <div className="card date-calendar" ref={calendar} popover="manual" role="group" aria-label={label}>
      <div className="date-calendar-head">
        <button type="button" className="btn sm" aria-label="Mês anterior" onClick={() => setMonth(new Date(year, index - 1, 1))}><ChevronLeft size={15} aria-hidden /></button>
        <select aria-label="Mês" value={index} onChange={(e) => setMonth(new Date(year, Number(e.target.value), 1))}>
          {MONTHS.map((name, i) => <option key={name} value={i}>{name}</option>)}
        </select>
        <select aria-label="Ano" value={year} onChange={(e) => setMonth(new Date(Number(e.target.value), index, 1))}>
          {Array.from({ length: lastYear - firstYear + 1 }, (_, i) => lastYear - i).map((y) => <option key={y} value={y}>{y}</option>)}
        </select>
        <button type="button" className="btn sm" aria-label="Próximo mês" onClick={() => setMonth(new Date(year, index + 1, 1))}><ChevronRight size={15} aria-hidden /></button>
      </div>
      <div className="date-days">
        {weekdays.map((day) => <small key={day}>{day}</small>)}
        {Array.from({ length: offset }, (_, i) => <span key={i} />)}
        {Array.from({ length: last }, (_, i) => {
          const day = i + 1;
          const iso = [year, String(index + 1).padStart(2, '0'), String(day).padStart(2, '0')].join('-');
          return <button key={iso} type="button" className={'btn sm' + (value === iso ? ' primary' : '')}
            disabled={blocked(iso)} aria-pressed={value === iso} onClick={() => { pick(iso); close(); }}>{day}</button>;
        })}
      </div>
      <div className="spread">
        <button type="button" className="btn sm" onClick={() => { pick(''); close(); }}>Limpar data</button>
        {(() => {
          const now = new Date();
          const iso = [now.getFullYear(), String(now.getMonth() + 1).padStart(2, '0'), String(now.getDate()).padStart(2, '0')].join('-');
          return <button type="button" className="btn sm" disabled={blocked(iso)} onClick={() => { pick(iso); close(); }}>Hoje</button>;
        })()}
      </div>
    </div>}
  </div>;
}
