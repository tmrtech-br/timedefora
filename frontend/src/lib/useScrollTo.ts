'use client';
import { useEffect, useRef } from 'react';

/** Card 503 (A23, O9): no celular o calendário do dia abre com a marca "Agora" no meio, não em 00h.
 *  Rola uma vez por `key` (o dia), sem mexer depois que a pessoa rolou. */
export function useScrollToNow(key: string, ready: boolean) {
  const ref = useRef<HTMLDivElement>(null);
  const done = useRef('');
  useEffect(() => {
    const box = ref.current, now = box?.querySelector('.cal2-now');
    if (!ready || !box || !now || done.current === key) return;
    done.current = key;
    box.scrollLeft += now.getBoundingClientRect().left - box.getBoundingClientRect().left - box.clientWidth / 2;
  }, [key, ready]);
  return ref;
}

/** Card 503 (A29): quem chega por um item de "Precisa de atenção" vê a lista já na tela. */
export function useReveal(active: boolean, ready: boolean) {
  const ref = useRef<HTMLElement>(null);
  useEffect(() => { if (active && ready) ref.current?.scrollIntoView({ block: 'start' }); }, [active, ready]);
  return ref;
}
