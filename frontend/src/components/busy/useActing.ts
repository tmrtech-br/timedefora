import { useRef, useState } from 'react';

/**
 * Ocupado por ação (card 506): cada botão gira só na sua, e um segundo clique da mesma ação não vira outro pedido.
 * A trava é a referência; o estado só existe para redesenhar.
 */
export function useActing() {
  const running = useRef(new Set<string>());
  const [, setTick] = useState(0);
  const isActing = (key: string) => running.current.has(key);
  async function act(key: string, task: () => Promise<unknown>) {
    if (running.current.has(key)) return;
    running.current.add(key);
    setTick((value) => value + 1);
    try { await task(); } finally {
      running.current.delete(key);
      setTick((value) => value + 1);
    }
  }
  return { isActing, act };
}
