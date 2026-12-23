'use client';

import { useEffect, useState } from 'react';
import { get } from '@/lib/api';
import { TEST_MODE_CLASS, TEST_MODE_KEY } from '@/lib/testMode';

type Health = { payments_simulated?: boolean; status?: string };

// Última resposta nesta aba: a faixa não some nem reaparece quando a casca é remontada.
let known: boolean | null = null;

/** Só o espaço da faixa, sem efeito nem chamada: a tela de checagem da manutenção não pode consultar nada. */
export function TestModeSpace() {
  return <p className="test-mode pending" aria-hidden="true">Pagamentos em modo de teste: nenhuma cobrança real.</p>;
}

/**
 * Faixa no topo enquanto "Pagamentos reais" estiver desligado (card 500, D3).
 * Por padrão não ocupa espaço. Quem já viu o modo de teste reserva o lugar antes da primeira pintura
 * (script do layout), para a página não ser empurrada. Sem resposta do servidor, não afirma nada.
 */
export default function TestModeNotice() {
  const [simulated, setSimulated] = useState<boolean | null>(known);
  useEffect(() => {
    get<Health>('/health').then((h) => {
      if (h.status === 'degraded' || typeof h.payments_simulated !== 'boolean') return setSimulated((old) => old ?? false);
      known = h.payments_simulated;
      setSimulated(known);
      document.documentElement.classList.toggle(TEST_MODE_CLASS, known);
      try { window.localStorage.setItem(TEST_MODE_KEY, known ? '1' : '0'); } catch { /* sem armazenamento */ }
    }).catch(() => setSimulated((old) => old ?? false));
  }, []);
  if (simulated === false) return null;
  if (simulated === null) return <TestModeSpace />;
  return <p className="test-mode">Pagamentos em modo de teste: nenhuma cobrança real.</p>;
}
