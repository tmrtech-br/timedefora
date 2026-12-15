import { useEffect } from 'react';

const EVENT = 'locaplay:detection-changed';

export function notifyDetectionChanged(consoleId: string) {
  window.dispatchEvent(new CustomEvent(EVENT, { detail: consoleId }));
}

/** Atualiza vínculos montados quando o reconhecimento muda neste painel. */
export function useDetectionRefresh(consoleId: string | undefined, reload: () => Promise<void>) {
  useEffect(() => {
    const refresh = (event: Event) => {
      if ((event as CustomEvent<string>).detail === consoleId) void reload();
    };
    window.addEventListener(EVENT, refresh);
    return () => window.removeEventListener(EVENT, refresh);
  }, [consoleId, reload]);
}
