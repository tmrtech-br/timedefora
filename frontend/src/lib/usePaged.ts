'use client';
import { useEffect, useState } from 'react';
import { useApi } from '@/lib/hooks';

export const PAGE_SIZE = 20;

/** Card 503 (A5): lista do painel em páginas, com o total. A API antiga (antes de reiniciar) ignora `paged` e
 *  devolve a lista cortada em `cap` itens: nesse caso as páginas são feitas aqui e `capped` avisa do corte.
 *  `local` faz, na lista inteira da API antiga, o filtro e a ordem que o servidor novo faz antes de paginar. */
export function usePaged<T>(path: string | null, cap: number, intervalMs = 0, pageSize = PAGE_SIZE, local?: (rows: T[]) => T[]) {
  const [page, setPage] = useState(0);
  const [shownPath, setShownPath] = useState(path);
  // filtro novo volta para a primeira página, antes da busca
  if (shownPath !== path) { setShownPath(path); setPage(0); }
  const current = shownPath === path ? page : 0;
  const res = useApi<T[] | { items: T[]; total: number }>(path === null ? null : `${path}${path.includes('?') ? '&' : '?'}paged=true&page_size=${pageSize}&offset=${current * pageSize}`, intervalMs);
  const legacy = Array.isArray(res.data) ? res.data : null;
  const answer = res.data && !Array.isArray(res.data) && Array.isArray(res.data.items) ? res.data : null;
  const whole = legacy && local ? local(legacy) : legacy;
  const rows = whole ? whole.slice(current * pageSize, (current + 1) * pageSize) : answer?.items ?? null;
  const total = whole ? whole.length : answer?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / pageSize));
  // a última página esvaziou (exclusão ou filtro no servidor): volta uma
  useEffect(() => { if (res.data && current >= pages) setPage(pages - 1); }, [res.data, current, pages]);
  return { rows, legacy: Boolean(legacy), total, page: current, setPage, pageSize, capped: Boolean(legacy && legacy.length >= cap), error: res.error, loading: res.loading, reload: res.reload, setData: res.setData };
}

/** A9: mesma paginação para uma lista que já está inteira na tela. */
export function useClientPage<T>(all: T[] | null, resetKey: string, pageSize = PAGE_SIZE) {
  const [page, setPage] = useState(0);
  const [key, setKey] = useState(resetKey);
  if (key !== resetKey) { setKey(resetKey); setPage(0); }
  const total = all?.length ?? 0;
  const current = key === resetKey ? Math.min(page, Math.max(0, Math.ceil(total / pageSize) - 1)) : 0;
  return { rows: all ? all.slice(current * pageSize, (current + 1) * pageSize) : null, total, page: current, setPage, pageSize, capped: false };
}
