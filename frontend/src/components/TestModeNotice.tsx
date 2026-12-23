'use client';

import { useEffect, useLayoutEffect, useState } from 'react';
import { get } from '@/lib/api';

type Health = { payments_simulated?: boolean; status?: string };

const KEY = 'tdf-test-mode';
// Última resposta nesta aba: a faixa não some nem reaparece quando a casca é remontada.
let known: boolean | null = null;

/**
 * Faixa no topo enquanto "Pagamentos reais" estiver desligado (card 500, D3).
 * O espaço fica reservado (invisível) até o servidor responder, para a página não ser empurrada depois.
 * Só deixa de reservar quando o servidor já confirmou pagamentos reais. Sem resposta, não afirma nada.
 */
export default function TestModeNotice() {
  const [simulated, setSimulated] = useState<boolean | null>(known);
  useLayoutEffect(() => {
    try { if (known === null && window.localStorage.getItem(KEY) === '0') setSimulated(false); } catch { /* sem armazenamento */ }
  }, []);
  useEffect(() => {
    get<Health>('/health').then((h) => {
      if (h.status === 'degraded' || typeof h.payments_simulated !== 'boolean') return;
      known = h.payments_simulated;
      setSimulated(known);
      try { window.localStorage.setItem(KEY, known ? '1' : '0'); } catch { /* sem armazenamento */ }
    }).catch(() => {});
  }, []);
  if (simulated === false) return null;
  return <p className={`test-mode${simulated ? '' : ' pending'}`} aria-hidden={simulated ? undefined : true}>Pagamentos em modo de teste: nenhuma cobrança real.</p>;
}
