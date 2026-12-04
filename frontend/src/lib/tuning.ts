/** MEL-0062: ajustes de atraso em teste, desligados por padrão e por aparelho.
 *  Ligar: ?atraso=40 (buffer de vídeo em ms) e ?mousedireto=1. Desligar: ?atraso=off e ?mousedireto=off.
 *  A escolha fica gravada neste navegador. */
export type Tuning = { jitterMs: number | null; rawMouse: boolean };

type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;
const JITTER = 'lp_tuning_atraso';
const RAW = 'lp_tuning_mousedireto';

export function readTuning(search: string, store: Store | null): Tuning {
  const query = new URLSearchParams(search);
  const read = (param: string, key: string) => {
    const value = query.get(param);
    try {
      if (value === 'off') store?.removeItem(key);
      else if (value !== null) store?.setItem(key, value);
      return value === 'off' ? null : value ?? store?.getItem(key) ?? null;
    } catch { return value === 'off' ? null : value; }   // armazenamento indisponível
  };
  const jitter = read('atraso', JITTER);
  const ms = jitter === null || jitter.trim() === '' ? NaN : Number(jitter);
  return { jitterMs: ms >= 0 && ms <= 1000 ? ms : null, rawMouse: read('mousedireto', RAW) === '1' };
}

export function currentTuning(): Tuning {
  if (typeof window === 'undefined') return { jitterMs: null, rawMouse: false };
  let store: Store | null = null;
  try { store = window.localStorage; } catch { /* navegação privada */ }
  return readTuning(window.location.search, store);
}

/** Alvo menor para a fila de vídeo/áudio do navegador; sem suporte, não faz nada. */
export function applyJitterTarget(receiver: unknown, ms: number | null): void {
  if (ms === null || !receiver || typeof receiver !== 'object' || !('jitterBufferTarget' in receiver)) return;
  try { (receiver as { jitterBufferTarget: number }).jitterBufferTarget = ms; } catch { /* valor recusado */ }
}

/** Prende o ponteiro; com `raw`, sem a aceleração do sistema, voltando ao modo comum se não houver suporte. */
export function lockPointer(element: Element | null, raw: boolean): void {
  if (!element?.requestPointerLock) return;
  if (!raw) { element.requestPointerLock(); return; }
  const request = element.requestPointerLock.bind(element) as (options?: { unadjustedMovement: boolean }) => unknown;
  try {
    const result = request({ unadjustedMovement: true });
    if (result instanceof Promise) result.catch((error: Error) => { if (error.name === 'NotSupportedError') request(); });
  } catch { request(); }
}
