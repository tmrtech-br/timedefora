'use client';
import { useEffect, useState } from 'react';
import { get } from '@/lib/api';

export type Origin = 'real' | 'test' | 'unpaid';

/** Card 503 (A1): o painel abre na origem em uso (pagamentos reais desligados = "Teste e simulação"), a mesma
 *  informação da faixa de modo de teste. `view` fica `null` até saber; a escolha de quem usa sempre vale. */
export function useOrigin(asked: Origin | null = null) {
  const [chosen, setView] = useState<Origin | null>(asked);
  const [inUse, setInUse] = useState<Origin | null>(null);
  useEffect(() => {
    let active = true;
    get<{ payments_simulated?: boolean }>('/health')
      .then((h) => { if (active) setInUse(h.payments_simulated === true ? 'test' : 'real'); })
      .catch(() => { if (active) setInUse('real'); });
    return () => { active = false; };
  }, []);
  return { view: chosen ?? inUse, setView, openedInTest: !chosen && inUse === 'test' };
}
