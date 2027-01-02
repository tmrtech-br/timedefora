'use client';

import { useEffect, useState } from 'react';

export const NOTICE_COOLDOWN_SECONDS = 5;

/** Contagem regressiva em segundos para botões de confirmação e avisos no fluxo de cadastro. */
export function useCooldown(seconds = NOTICE_COOLDOWN_SECONDS, active = true): number {
  const total = seconds > 0 ? Math.ceil(seconds) : 0;
  const [state, setState] = useState<{ active: boolean; total: number; remaining: number }>(() => ({
    active,
    total,
    remaining: active ? total : 0,
  }));

  if (state.active !== active || state.total !== total) {
    setState({ active, total, remaining: active ? total : 0 });
  }

  const remaining = state.active === active && state.total === total
    ? (active ? state.remaining : 0)
    : (active ? total : 0);

  useEffect(() => {
    if (!active || total <= 0) return;
    const timer = setInterval(() => {
      setState((prev) => {
        if (!prev.active || prev.remaining <= 1) {
          clearInterval(timer);
          return prev.remaining === 0 ? prev : { ...prev, remaining: 0 };
        }
        return { ...prev, remaining: prev.remaining - 1 };
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [active, total]);

  return remaining;
}

/** Formata o rótulo do botão com a contagem regressiva enquanto o cooldown está ativo. */
export function cooldownLabel(label: string, remaining: number): string {
  return remaining > 0 ? `${label} (${remaining} s)` : label;
}
