'use client';
import { useEffect, useRef, useState } from 'react';

/**
 * Card 506: tempos do indicador de carregamento. Só aparece se a ação passar de `delay`, fica no mínimo `min`
 * (sem piscar), marca `slow` quando a espera passa de `slowAfter` e `stalled` quando passa de `releaseAfter`
 * (hora de liberar a tela; a requisição em si não é cancelada).
 */
export function useBusy(active: boolean, { delay = 300, min = 500, slowAfter = 8000, releaseAfter = 30000 } = {}) {
  const [visible, setVisible] = useState(false);
  const [slow, setSlow] = useState(false);
  const [stalled, setStalled] = useState(false);
  const since = useRef(0);

  useEffect(() => {
    if (active === visible) return;
    const wait = active ? delay : Math.max(0, min - (Date.now() - since.current));
    const timer = window.setTimeout(() => {
      if (active) since.current = Date.now();
      setVisible(active);
    }, wait);
    return () => window.clearTimeout(timer);
  }, [active, visible, delay, min]);

  useEffect(() => {
    if (!active) return;
    const timer = window.setTimeout(() => setSlow(true), slowAfter);
    return () => { window.clearTimeout(timer); setSlow(false); };
  }, [active, slowAfter]);

  useEffect(() => {
    if (!active) return;
    const timer = window.setTimeout(() => setStalled(true), releaseAfter);
    return () => { window.clearTimeout(timer); setStalled(false); };
  }, [active, releaseAfter]);

  return { visible, slow: slow && active, stalled: stalled && active };
}
