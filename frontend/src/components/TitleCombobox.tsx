'use client';
import { Fragment, useEffect, useId, useRef, useState } from 'react';
import { api } from '@/lib/api';
import styles from './TitleCombobox.module.css';

type Page = { titles: string[]; total: number; has_more: boolean; system_total?: number };
export type TitleSelection = { title: string; isSystem: boolean };
const PAGE = 30;
const DELAY_MS = 250;
const plain = (value: string) => value.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();

/** Destaca o trecho digitado, sem diferenciar acento nem maiúsculas. */
function Highlight({ text, query }: { text: string; query: string }) {
  const needle = plain(query.trim());
  if (!needle) return <>{text}</>;
  // NFD só separa os acentos; o comprimento muda por caractere, então o índice é achado letra a letra
  const folded = Array.from(text).map((ch) => plain(ch));
  const flat = folded.join('');
  const start = flat.indexOf(needle);
  if (start < 0) return <>{text}</>;
  let pos = 0; let from = -1; let to = -1;
  Array.from(text).forEach((_, i) => {
    const next = pos + folded[i].length;
    if (from < 0 && next > start) from = i;
    if (to < 0 && next >= start + needle.length) to = i + 1;
    pos = next;
  });
  if (from < 0 || to < 0) return <>{text}</>;
  const chars = Array.from(text);
  return <>{chars.slice(0, from).join('')}<mark>{chars.slice(from, to).join('')}</mark>{chars.slice(to).join('')}</>;
}

/**
 * Título do jogo com lista suspensa pesquisável (MEL-0096). Digitar filtra; rolar traz mais nomes;
 * texto fora da lista continua válido (entrada livre). O valor entregue é sempre o texto do campo.
 */
export default function TitleCombobox({ value, onChange, onSelect, disabled, maxLength, id: givenId, onBlur, onInvalid, ...aria }: {
  value: string; onChange: (value: string) => void; onSelect?: (selection: TitleSelection) => void; disabled?: boolean; maxLength?: number; id?: string;
  'aria-describedby'?: string; 'aria-invalid'?: boolean; required?: boolean; 'aria-required'?: boolean;
  // injetados pelo <Field>: marcam o campo como tocado e mostram a mensagem de validação
  onBlur?: React.FocusEventHandler<HTMLInputElement>; onInvalid?: React.FormEventHandler<HTMLInputElement>;
}) {
  const auto = useId();
  const id = givenId ?? auto;
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<string[]>([]);
  const [more, setMore] = useState(false);
  const [systemTotal, setSystemTotal] = useState(0);   // quantos nomes (do início da lista) vêm dos jogos cadastrados no site
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [active, setActive] = useState(-1);
  const run = useRef(0);
  const loadedQuery = useRef<string | null>(null);   // busca a que a lista atual pertence (não paginar com outra)
  const list = useRef<HTMLUListElement>(null);

  async function load(query: string, offset: number) {
    const mine = ++run.current;
    const asked = query.trim();
    setLoading(true);
    try {
      const page = await api<Page>(`/games/title-suggestions?q=${encodeURIComponent(query.trim())}&limit=${PAGE}&offset=${offset}`);
      if (mine !== run.current) return;
      setItems((cur) => (offset ? [...cur, ...page.titles.filter((t) => !cur.includes(t))] : page.titles));
      setMore(page.has_more); setSystemTotal(page.system_total ?? 0); setFailed(false); loadedQuery.current = asked;
      if (!offset) setActive(-1);
    } catch {
      if (mine === run.current) { setFailed(true); if (!offset) setItems([]); setMore(false); }
    } finally {
      if (mine === run.current) setLoading(false);
    }
  }

  // sem chamada a cada tecla: espera uma pausa curta na digitação
  useEffect(() => {
    if (!open || disabled) return;
    const timer = window.setTimeout(() => { void load(value, 0); }, DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [value, open, disabled]);

  function pick(title: string, index: number) {
    onChange(title);
    setOpen(false);
    setActive(-1);
    onSelect?.({ title, isSystem: index < systemTotal });
  }
  function move(step: number) {
    setOpen(true);
    if (!items.length) return;
    setActive((cur) => {
      const next = Math.max(0, Math.min(items.length - 1, cur + step));
      document.getElementById(`${id}-opt-${next}`)?.scrollIntoView({ block: 'nearest' });
      return next;
    });
  }
  function onScroll() {
    const el = list.current;
    if (el && more && !loading && loadedQuery.current === value.trim() && el.scrollTop + el.clientHeight >= el.scrollHeight - 24) void load(value, items.length);
  }
  const query = value.trim();
  const exact = items.some((t) => plain(t) === plain(query));
  const showList = open && !disabled;

  return <div className={styles.root}>
    <input {...aria} id={id} type="text" role="combobox" autoComplete="off" disabled={disabled} maxLength={maxLength}
      aria-expanded={showList} aria-controls={`${id}-list`} aria-autocomplete="list"
      aria-activedescendant={showList && active >= 0 ? `${id}-opt-${active}` : undefined}
      placeholder="Buscar ou digitar o título" value={value}
      onChange={(e) => { onChange(e.target.value); setOpen(true); setActive(-1); }} onInvalid={onInvalid}
      onFocus={() => setOpen(true)} onClick={() => setOpen(true)} onBlur={(e) => { setOpen(false); onBlur?.(e); }}
      onKeyDown={(e) => {
        if (e.key === 'ArrowDown') { e.preventDefault(); if (showList) move(1); else setOpen(true); }
        else if (e.key === 'ArrowUp') { e.preventDefault(); move(-1); }
        else if (e.key === 'Enter' && showList && active >= 0 && items[active]) { e.preventDefault(); pick(items[active], active); }
        else if (e.key === 'Escape' && showList) { e.preventDefault(); e.stopPropagation(); setOpen(false); }
      }} />
    {showList && <ul ref={list} className={styles.list} id={`${id}-list`} role="listbox" aria-label="Nomes de jogos" onScroll={onScroll}>
      {items.map((title, i) => <Fragment key={title}>
        {i === systemTotal && i > 0 && <li className={styles.sep} role="presentation"><span>Da PSN Store</span></li>}
        <li id={`${id}-opt-${i}`} role="option" aria-selected={plain(title) === plain(query)} data-active={i === active}
          onMouseDown={(e) => { e.preventDefault(); pick(title, i); }} onMouseEnter={() => setActive(i)}>
          <Highlight text={title} query={query} /></li>
      </Fragment>)}
      {loading && <li className={styles.note} role="presentation">Buscando…</li>}
      {!loading && failed && <li className={styles.note} role="presentation">Lista indisponível agora. Pode digitar o nome do jogo.</li>}
      {!loading && !failed && !items.length && <li className={styles.note} role="presentation">{query ? 'Nenhum nome parecido. O texto digitado será usado como título.' : 'Nenhum nome guardado ainda. Digite o título.'}</li>}
      {!loading && !failed && !!items.length && query && !exact && <li className={styles.free} role="presentation">Não está na lista? Continue digitando: o texto será usado como título.</li>}
    </ul>}
  </div>;
}
