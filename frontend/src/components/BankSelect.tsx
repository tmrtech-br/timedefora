'use client';
import { useId, useMemo, useRef, useState } from 'react';
import { BANKS } from '@/lib/banks';
import styles from './BankSelect.module.css';

const plain = (value: string) => value.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();
const INDEX = BANKS.map(([code, short, full]) => ({ code, short, full, search: plain(`${code} ${short} ${full}`) }));
// Instituições mais usadas aparecem primeiro enquanto nada foi digitado.
const COMMON = ['001', '104', '341', '237', '033', '260', '077', '336', '212', '290', '380', '756', '748'];
const FIRST = [...COMMON.map((code) => INDEX.find((bank) => bank.code === code)).filter((b): b is (typeof INDEX)[number] => !!b), ...INDEX.filter((b) => !COMMON.includes(b.code))];

/** Escolha da instituição por código ou nome. O formulário recebe o código de 3 dígitos em `name`. */
export default function BankSelect({ name }: { name: string }) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState('');
  const [code, setCode] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [error, setError] = useState('');
  const words = plain(text).split(/\s+/).filter(Boolean);
  const matches = useMemo(() => (code || !words.length ? FIRST : INDEX.filter((bank) => words.every((word) => bank.search.includes(word)))), [text, code]); // eslint-disable-line react-hooks/exhaustive-deps
  const shown = matches.slice(0, 60);

  function pick(bank: (typeof INDEX)[number]) {
    setCode(bank.code); setText(`${bank.code} · ${bank.short}`); setOpen(false); setError('');
    input.current?.setCustomValidity('');
  }
  function typed(value: string) {
    setText(value); setCode(''); setOpen(true); setActive(0); setError('');
    input.current?.setCustomValidity(value ? 'Escolha uma instituição da lista.' : '');
  }
  function move(step: number) {
    setOpen(true);
    setActive((current) => {
      const next = Math.max(0, Math.min(shown.length - 1, current + step));
      document.getElementById(`${id}-${next}`)?.scrollIntoView({ block: 'nearest' });
      return next;
    });
  }

  return (
    <div className={`field ${styles.field}${error ? ' invalid' : ''}`}>
      <div className="field-label"><label htmlFor={id}>Banco<span className="req" aria-hidden> *</span></label></div>
      <input id={id} ref={input} type="text" role="combobox" autoComplete="off" required aria-expanded={open} aria-controls={`${id}-list`}
        aria-activedescendant={open && shown[active] ? `${id}-${active}` : undefined} aria-invalid={error ? true : undefined}
        aria-describedby={error ? `${id}-err` : undefined} placeholder="Digite o nome ou o código" value={text}
        onChange={(e) => typed(e.target.value)} onClick={() => setOpen(true)} onBlur={() => setOpen(false)}
        onInvalid={(e) => { e.preventDefault(); setOpen(false); setError(text ? 'Escolha uma instituição da lista.' : 'Preencha este campo.'); const form = e.currentTarget.form; if (form?.querySelector('input:invalid, select:invalid') === e.currentTarget) e.currentTarget.focus(); }}
        onKeyDown={(e) => {
          // pelo teclado, a primeira seta só abre a lista
          if (e.key === 'ArrowDown') { e.preventDefault(); if (open) move(1); else setOpen(true); }
          else if (e.key === 'ArrowUp') { e.preventDefault(); move(-1); }
          else if (e.key === 'Enter' && open && shown[active]) { e.preventDefault(); pick(shown[active]); }
          else if (e.key === 'Escape') setOpen(false);
        }} />
      <input type="hidden" name={name} value={code} />
      {open && (
        <ul className={styles.list} id={`${id}-list`} role="listbox" aria-label="Instituições">
          {shown.map((bank, i) => (
            <li key={bank.code} id={`${id}-${i}`} role="option" aria-selected={bank.code === code} data-active={i === active}
              onMouseDown={(e) => { e.preventDefault(); pick(bank); }} onMouseEnter={() => setActive(i)}>
              <b>{bank.code}</b><span>{bank.short}<small>{bank.full}</small></span>
            </li>
          ))}
          {!shown.length && <li className={styles.none}>Nenhuma instituição encontrada.</li>}
          {matches.length > shown.length && <li className={styles.none}>Mostrando {shown.length} de {matches.length}. Digite para filtrar.</li>}
        </ul>
      )}
      {error && <span id={`${id}-err`} className="err" role="alert">{error}</span>}
    </div>
  );
}
